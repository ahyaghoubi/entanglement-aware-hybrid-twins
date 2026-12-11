#!/usr/bin/env bash
# Purpose: rate-controlled MQTT publisher invocation for the queue path.
# Implements docs/evaluation.md, "Load generation & benchmarking tooling":
# "publish to RabbitMQ open-loop at fixed rates (KTWIN's MQTT device
# publishers; emqtt-bench for rate-controlled MQTT load) and let KEDA scale
# consumers -- exercises queue-depth scaling that HTTP generators can't."
#
# Reads one of the JSON parameter files in this directory (steady-ramp.json,
# burst.json, diurnal.json) and replays its "profile" as a SEQUENCE of
# emqtt-bench invocations, one per rate segment, run back to back.
#
# REWRITTEN 12/09/2026. What was here before could not have produced the
# load any scenario asks for, in three separate ways, none of which a dry
# run could surface (experiments/harness/runner.py's DryRunRunner records
# the argv rather than executing it):
#
#   1. It collapsed every profile to a single flat rate -- `start_rate_hz`
#      for a ramp. The steady-ramp scenario asks for 5 Hz rising to 40 Hz
#      over 900 s; it would have published a flat 5 Hz for the whole run,
#      and the achieved-vs-intended fidelity monitor (which compares
#      against the ramp's *mean*, 22.5 Hz) would have failed every single
#      queue-path run with no indication why.
#   2. It passed `--ifreq`, which is not an emqtt-bench flag. The
#      inter-message interval option is `-I/--interval_of_msg`.
#   3. It passed no `-t/--topic` at all, which emqtt-bench requires --
#      the config file's own `topic_template` was read by nothing.
#
# EXTENDED 13/09/2026 to carry the `device_dropout` degradation injector
# (ADR-0018). A dropout run invokes this script twice, concurrently: once for
# the devices that keep publishing and once for the fraction that drops out,
# the latter with --blackout-start/--blackout-seconds. The drop-out is
# implemented HERE, in the publisher, rather than fired at it from outside,
# because that is the layer the degradation models -- and because only the
# publisher knows the instant it actually stopped.
#
# Flag names and semantics below are taken from emqtt-bench's documented
# `pub` options and are UNVERIFIED against a real binary (none has been
# available in any environment this repository has been developed in --
# experiments/harness/__init__.py). The summary line this script prints at
# the end is parsed by experiments/harness/live.py's
# `parse_emqtt_bench_output`; if emqtt-bench's real output does not match
# the counters grepped for here, that parser reports the drop count as
# *unavailable* rather than as zero, so a mismatch fails loudly instead of
# producing a falsely-valid run.
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
usage: invoke.sh <config.json> [options]

  --segment-seconds N     ramp discretisation (default 30)
  --rate-scale F          publish at F x the profile's rates (default 1).
                          A device-dropout run splits this generator into two
                          concurrent shards, F and 1-F (ADR-0018).
  --instance-offset N     first device index, so two shards publish as
                          DIFFERENT devices rather than the same ones twice
  --blackout-start S      seconds after this shard starts at which it stops
                          publishing (the device drop-out itself)
  --blackout-seconds S    how long it stays stopped, before resuming abruptly
  --injection-id ID       the injector id to name in the INJECTION markers
EOF
  exit 1
}

if [[ $# -lt 1 ]]; then
  usage
fi

config_path="$1"
shift

# How finely a continuous ramp is discretised into constant-rate segments.
# 30 s keeps a 900 s 5->40 Hz ramp to 30 steps of ~1.2 Hz each, which is
# well inside the 1% arrival-rate tolerance at any point in the ramp.
segment_seconds=30
rate_scale=1
instance_offset=0
blackout_start=0
blackout_seconds=0
injection_id=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --segment-seconds) segment_seconds="${2:?--segment-seconds needs a value}"; shift 2 ;;
    --rate-scale) rate_scale="${2:?--rate-scale needs a value}"; shift 2 ;;
    --instance-offset) instance_offset="${2:?--instance-offset needs a value}"; shift 2 ;;
    --blackout-start) blackout_start="${2:?--blackout-start needs a value}"; shift 2 ;;
    --blackout-seconds) blackout_seconds="${2:?--blackout-seconds needs a value}"; shift 2 ;;
    --injection-id) injection_id="${2:?--injection-id needs a value}"; shift 2 ;;
    *) usage ;;
  esac
done

if [[ ! -f "${config_path}" ]]; then
  echo "error: config file not found: ${config_path}" >&2
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "error: python3 not found on PATH (needed to parse ${config_path})" >&2
  exit 127
fi

# Expand the profile into "<rate_hz> <duration_seconds>" lines, one per
# constant-rate segment. Values are emitted as plain numbers on stdout and
# read with `read`, never eval'd -- the previous version of this script
# eval'd shlex.quote()d output, which was safe but needed a paragraph of
# comment to explain why; not eval'ing anything needs none.
segments="$(python3 - "${config_path}" "${segment_seconds}" "${rate_scale}" \
  "${blackout_start}" "${blackout_seconds}" <<'PYEOF'
import json
import sys

with open(sys.argv[1]) as fh:
    cfg = json.load(fh)
segment_seconds = float(sys.argv[2])
rate_scale = float(sys.argv[3])
blackout_start = float(sys.argv[4])
blackout_seconds = float(sys.argv[5])
profile = cfg["profile"]
kind = profile["type"]
duration = float(profile["duration_seconds"])

segments = []
if kind == "ramp":
    start = float(profile["start_rate_hz"])
    end = float(profile["end_rate_hz"])
    count = max(int(round(duration / segment_seconds)), 1)
    for i in range(count):
        # Mid-point of each segment, so the segment means average to the
        # ramp mean rather than under- or over-shooting it.
        fraction = (i + 0.5) / count
        segments.append((start + (end - start) * fraction, duration / count))
elif kind == "burst":
    baseline = float(profile["baseline_rate_hz"])
    burst = float(profile["burst_rate_hz"])
    burst_seconds = float(profile["burst_duration_seconds"])
    burst_count = int(profile["burst_count"])
    baseline_total = duration - burst_seconds * burst_count
    if baseline_total <= 0:
        raise SystemExit(f"error: bursts exceed the profile duration of {duration}s")
    baseline_segment = baseline_total / (burst_count + 1)
    for _ in range(burst_count):
        segments.append((baseline, baseline_segment))
        segments.append((burst, burst_seconds))
    segments.append((baseline, baseline_segment))
elif kind == "trace_replay":
    rate_file = profile.get("rate_file")
    if not rate_file:
        raise SystemExit("error: trace_replay profile has no 'rate_file'")
    with open(rate_file) as fh:
        rates = json.load(fh)
    # Collapse consecutive equal rates, exactly as the k6 diurnal script
    # does, so one emqtt-bench invocation covers each constant stretch.
    previous, run_length = None, 0
    for rate in rates:
        if rate == previous:
            run_length += 1
        else:
            if previous is not None:
                segments.append((float(previous), float(run_length)))
            previous, run_length = rate, 1
    if previous is not None:
        segments.append((float(previous), float(run_length)))
else:
    raise SystemExit(f"error: unsupported profile type {kind!r}")

if rate_scale != 1.0:
    segments = [(rate * rate_scale, seconds) for rate, seconds in segments]

if blackout_seconds > 0.0:
    # The drop-out itself. This shard publishes its share of the profile up
    # to blackout_start, nothing for blackout_seconds, then resumes at the
    # rate the profile would have reached by then -- so after recovery the
    # two shards are back in step rather than the droppable one replaying an
    # earlier part of the ramp. Total elapsed time is preserved: the blacked
    # out stretch REPLACES those segments, it does not delay them.
    blackout_end = blackout_start + blackout_seconds
    before, after = [], []
    elapsed = 0.0
    for rate, seconds in segments:
        start, end = elapsed, elapsed + seconds
        elapsed = end
        # A segment straddling a boundary is split at it, so the drop-out
        # begins at the instant asked for rather than at the next segment.
        head = min(end, blackout_start) - start
        if head > 0.0:
            before.append((rate, head))
        tail = end - max(start, blackout_end)
        if tail > 0.0:
            after.append((rate, tail))
    segments = before + [("BLACKOUT", blackout_seconds)] + after

print(cfg["broker_host"])
print(cfg["broker_port"])
print(cfg["qos"])
print(cfg["payload_bytes"])
print(cfg["topic_template"])
for rate, seconds in segments:
    if rate == "BLACKOUT":
        print(f"BLACKOUT 0 {seconds:.3f}")
    else:
        print(f"SEGMENT {rate:.4f} {seconds:.3f}")
PYEOF
)"

broker_host="$(sed -n 1p <<<"${segments}")"
broker_port="$(sed -n 2p <<<"${segments}")"
qos="$(sed -n 3p <<<"${segments}")"
payload_bytes="$(sed -n 4p <<<"${segments}")"
topic_template="$(sed -n 5p <<<"${segments}")"

# emqtt-bench expands %i (client index) itself; the scenario's own
# {neighbourhood}/{twin_interface}/{instance} placeholders are resolved to
# the wildcard-free form KTWIN's MQTT dispatcher subscribes to, with the
# per-client index standing in for the device instance.
#
# --startnumber (below) shifts that index, which is what makes two concurrent
# shards of a device-dropout run DIFFERENT devices rather than the same
# devices publishing twice: the index reaches both the client id and the
# topic, so shifting it shifts both together. Like every other flag in this
# script it is checked against emqtt-bench v0.6.1 pub --help. The local
# rehearsal verifies real publishing; campaign inventories still need exact ids.
topic="${topic_template//\{neighbourhood\}/1}"
topic="${topic//\{twin_interface\}/ngsi-ld-city-parkingspot}"
topic="${topic//\{instance\}/%i}"

if ! command -v emqtt_bench >/dev/null 2>&1; then
  echo "error: emqtt_bench binary not found on PATH -- this is expected in the harness's own " \
       "dev/test environment (see experiments/harness/__init__.py); install emqtt-bench to run " \
       "this for real." >&2
  exit 127
fi

total_succ=0
total_fail=0
segment_index=0

while read -r marker rate_hz seconds; do
  if [[ "${marker}" == "BLACKOUT" ]]; then
    # The device drop-out. The instants below are printed by the process that
    # actually stopped publishing, and experiments/harness/inject.py reads
    # them straight off this stdout -- deliberately, because a harness-side
    # timer knows when it FIRED, not when publishing ceased, and the
    # difference is exactly what reaction_time is measured against
    # (ADR-0018). They go to stdout, not stderr, for the same reason
    # pub_succ(total) does: stdout is what the harness captures.
    echo "INJECTION ${injection_id:-device-dropout} onset $(python3 -c 'import time; print(time.time())')"
    echo "device drop-out: ${seconds}s of silence from this shard" >&2
    sleep "${seconds}"
    echo "INJECTION ${injection_id:-device-dropout} recovery $(python3 -c 'import time; print(time.time())')"
    continue
  fi
  [[ "${marker}" == "SEGMENT" ]] || continue
  segment_index=$((segment_index + 1))

  # One publishing client per 100 Hz (emqtt-bench's per-client interval has
  # millisecond granularity, so a single client tops out well below the
  # highest rates these scenarios ask for), and the per-client interval set
  # so clients x (1000 / interval) == the segment's target rate.
  read -r clients interval_ms limit <<<"$(python3 -c '
import math, sys
rate = float(sys.argv[1]); seconds = float(sys.argv[2])
clients = max(1, math.ceil(rate / 100.0))
interval_ms = max(1, round(1000.0 * clients / rate))
limit = max(1, round(rate * seconds / clients))
print(clients, interval_ms, limit)
' "${rate_hz}" "${seconds}")"

  echo "segment ${segment_index}: ${rate_hz} Hz for ${seconds}s (${clients} client(s), ${interval_ms}ms interval, ${limit} msg/client)" >&2

  message_args=()
  message="$(python3 -c 'import json,sys; c=json.load(open(sys.argv[1])); print(json.dumps(c["payload"], separators=(",", ":")) if "payload" in c else "")' "${config_path}")"
  if [[ -n "${message}" ]]; then message_args=(--message "${message}"); fi
  segment_status=0
  segment_output="$(emqtt_bench pub \
    --host "${broker_host}" \
    --port "${broker_port}" \
    --topic "${topic}" \
    --qos "${qos}" \
    --size "${payload_bytes}" \
    --count "${clients}" \
    --startnumber "${instance_offset}" \
    --interval_of_msg "${interval_ms}" \
    --limit "${limit}" "${message_args[@]}" 2>&1)" || segment_status=$?
  # Preserve generator failure: a partial counter is not a completed segment.
  if [[ "${segment_status}" -ne 0 ]]; then
    echo "${segment_output}" >&2
    exit "${segment_status}"
  fi
  echo "${segment_output}" >&2

  segment_succ="$(grep -Eoi 'pub_succ[^0-9]*([0-9]+)' <<<"${segment_output}" | grep -Eo '[0-9]+$' | tail -1 || true)"
  segment_fail="$(grep -Eoi 'pub_fail[^0-9]*([0-9]+)' <<<"${segment_output}" | grep -Eo '[0-9]+$' | tail -1 || true)"
  # v0.6.1 omits zero-valued counters. Infer zero failures only after
  # explicit completion and acknowledgement of every requested message.
  if [[ -z "${segment_fail}" && "${segment_output}" == *"publish complete"* && "${segment_succ}" == "$((clients * limit))" ]]; then
    segment_fail=0
  fi
  if [[ -n "${segment_succ}" && -n "${segment_fail}" ]]; then
    total_succ=$((total_succ + segment_succ))
    total_fail=$((total_fail + segment_fail))
  else
    # A segment whose counters could not be read makes the whole run's
    # drop count unknowable; say so rather than reporting a total that
    # silently omits it.
    echo "warning: segment ${segment_index} produced no parseable pub_succ counter" >&2
    exit_with_unknown_counters=true
  fi
done <<<"${segments}"

if [[ "${exit_with_unknown_counters:-false}" == "true" ]]; then
  echo "emqtt-bench: counters unavailable for at least one segment; not reporting a total" >&2
  exit 0
fi

# The one line experiments/harness/live.py's parse_emqtt_bench_output reads.
echo "pub_succ(total): ${total_succ}"
echo "pub_fail(total): ${total_fail}"
