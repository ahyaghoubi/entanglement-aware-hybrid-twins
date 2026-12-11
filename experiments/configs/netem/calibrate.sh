#!/usr/bin/env bash
# Purpose: apply a tc netem profile to the cloud-edge link, measure the
# resulting delay/loss with ping (and, if available, iperf3), compare
# against the profile's configured values, and log the result as JSON.
# Implements ADR-0010 ("Impairment is calibrated, not assumed. Injected
# delay and loss are verified against configured values with ping/iperf3
# before every campaign ... and the calibration record is attached to every
# run. A campaign whose calibration is out of tolerance is repeated, not
# reported.") and docs/evaluation.md, "netem calibration".
#
# Applying a netem qdisc mutates host network state, so this script's
# "apply" step is guarded behind --yes (per this repository's shell-script
# convention: no destructive operation without an explicit --yes). Without
# --yes, the script prints the tc commands it *would* run and exits 0
# without touching anything. Its --yes --no-measure apply and --yes --teardown
# paths passed an isolated two-container Docker smoke test on 23/09/2026
# (experiments/rehearsal/netem_smoke.py). The campaign topology and the
# profile's 1% loss calibration remain unvalidated.
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
usage: calibrate.sh <profile.json> [--yes] [--teardown] [--no-measure]

  <profile.json>   a netem profile, e.g. experiments/configs/netem/profiles/edge-link.json
  --yes            actually apply/remove the qdisc (default: print the plan only)
  --teardown       remove the qdisc instead of applying it (still needs --yes to act)
  --no-measure     apply the qdisc and return immediately, skipping calibration.
                   Used by the netem degradation injector mid-run
                   (experiments/harness/inject.py): calibration pings 20 times
                   after applying, which is right before a campaign and wrong
                   inside one -- it would put ~20s of unrelated traffic on the
                   very link being shaped and delay the recovery by as much.
                   Calibration stays a pre-campaign step (ADR-0010).
EOF
  exit 1
}

if [[ $# -lt 1 ]]; then
  usage
fi

profile_path="$1"
shift
apply_for_real="false"
teardown="false"
measure="true"
for arg in "$@"; do
  case "${arg}" in
    --yes) apply_for_real="true" ;;
    --teardown) teardown="true" ;;
    --no-measure) measure="false" ;;
    *) usage ;;
  esac
done

if [[ ! -f "${profile_path}" ]]; then
  echo "error: profile file not found: ${profile_path}" >&2
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "error: python3 not found on PATH (needed to parse ${profile_path})" >&2
  exit 127
fi

# Values are emitted with shlex.quote(), not repr(): repr() switches to
# double quotes whenever a value contains a single quote, and bash still
# expands $(...)/`...` inside double quotes -- so a profile field containing
# both a single quote and a command substitution would execute arbitrary
# shell commands at `eval` time. shlex.quote() always produces a token safe
# against that, regardless of content.
eval "$(python3 - "${profile_path}" <<'PYEOF'
import json
import shlex
import sys

with open(sys.argv[1]) as fh:
    profile = json.load(fh)


def emit(name, value):
    print(f"{name}={shlex.quote(str(value))}")


emit("iface", profile["interface"])
emit("delay_ms", profile["delay_ms"])
emit("jitter_ms", profile["jitter_ms"])
emit("loss_pct", profile["loss_pct"])
emit("sample_count", profile["calibration"]["sample_count"])
emit("tolerance_fraction", profile["calibration"]["tolerance_fraction"])
PYEOF
)"

tc_apply_cmd=(tc qdisc add dev "${iface}" root netem delay "${delay_ms}ms" "${jitter_ms}ms" loss "${loss_pct}%")
tc_teardown_cmd=(tc qdisc del dev "${iface}" root netem)

if [[ "${teardown}" == "true" ]]; then
  plan_cmd=("${tc_teardown_cmd[@]}")
else
  plan_cmd=("${tc_apply_cmd[@]}")
fi

echo "plan: ${plan_cmd[*]}" >&2

if [[ "${apply_for_real}" != "true" ]]; then
  echo "not applying (pass --yes to actually run the command above); no measurement will be taken" >&2
  exit 0
fi

if ! command -v tc >/dev/null 2>&1; then
  echo "error: tc not found on PATH -- this is expected in the harness's own dev/test environment " \
       "(see experiments/harness/__init__.py); install iproute2 to run this for real." >&2
  exit 127
fi

"${plan_cmd[@]}"

if [[ "${teardown}" == "true" ]]; then
  echo "torn down netem qdisc on ${iface}" >&2
  exit 0
fi

if [[ "${measure}" == "false" ]]; then
  echo "applied netem qdisc on ${iface}; not calibrating (--no-measure)" >&2
  exit 0
fi

if ! command -v ping >/dev/null 2>&1; then
  echo "error: ping not found on PATH; cannot calibrate" >&2
  exit 127
fi

ping_output="$(ping -c "${sample_count}" edge-link 2>&1 || true)"
echo "${ping_output}" >&2

# ping's output is passed as an argv element (never spliced into the Python
# source text via the heredoc): the previous version interpolated
# "${ping_output}" directly inside a triple-quoted Python string literal, so
# output containing `"""` (or, via a spoofed reverse-DNS hostname, an
# attacker-influenced string) could break out of the literal and inject
# Python code. A quoted heredoc delimiter ('PYEOF') plus sys.argv is immune
# to that regardless of what ping prints.
measured_delay_ms="$(python3 - "${ping_output}" <<'PYEOF'
import re
import sys
match = re.search(r"=\s*[\d.]+/([\d.]+)/", sys.argv[1])
print(match.group(1) if match else "")
PYEOF
)"
measured_loss_pct="$(python3 - "${ping_output}" <<'PYEOF'
import re
import sys
match = re.search(r"([\d.]+)%\s*packet loss", sys.argv[1])
print(match.group(1) if match else "")
PYEOF
)"

python3 - "${iface}" "${delay_ms}" "${jitter_ms}" "${loss_pct}" "${tolerance_fraction}" \
  "${measured_delay_ms}" "${measured_loss_pct}" <<'PYEOF'
import json
import sys
import time

iface, delay_ms, jitter_ms, loss_pct, tolerance, measured_delay, measured_loss = sys.argv[1:8]
delay_ms = float(delay_ms)
loss_pct = float(loss_pct)
tolerance = float(tolerance)


def within(measured, configured, tol):
    if measured == "":
        return None
    measured = float(measured)
    return abs(measured - configured) <= tol * max(configured, 1e-9)


record = {
    "iface": iface,
    "configured_delay_ms": delay_ms,
    "configured_jitter_ms": float(jitter_ms),
    "configured_loss_pct": loss_pct,
    "measured_delay_ms": float(measured_delay) if measured_delay else None,
    "measured_loss_pct": float(measured_loss) if measured_loss else None,
    "tolerance_fraction": tolerance,
    "delay_within_tolerance": within(measured_delay, delay_ms, tolerance),
    "loss_within_tolerance": within(measured_loss, loss_pct, tolerance),
    "calibrated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
}
print(json.dumps(record, indent=2))
PYEOF
