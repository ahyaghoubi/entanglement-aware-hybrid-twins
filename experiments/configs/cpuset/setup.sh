#!/usr/bin/env bash
# Purpose: pin the load generator and the k3d cluster to disjoint physical
# cores. Implements docs/evaluation.md, "Machine-state controls": "load
# generator pinned to dedicated physical cores via host-level cpusets,
# disjoint from the k3d node containers", as decided in
# docs/decisions/ADR-0021-cpuset-isolation-mechanism.md.
#
# Two halves, because a running k3d cluster cannot be moved under a new
# cgroup parent:
#
#   generator  a persistent systemd slice, /etc/systemd/system/generator.slice,
#              with AllowedCPUs=<generator-cpu-list>. The harness launches
#              every load command inside it (`systemd-run --scope
#              --slice=generator.slice`, harness.live.generator_argv), and
#              reads its CPU time from /sys/fs/cgroup/generator.slice.
#   cluster    every container labelled k3d.cluster=<cluster> gets
#              `docker update --cpuset-cpus <cluster-cpu-list>`. That writes
#              cpuset.cpus on the container's own cgroup (a kernel cpuset, not
#              a CFS --cpus quota) and persists across container restarts,
#              but NOT across a cluster recreate: rerun this script after one.
#
# Until 26/09/2026 this script created two bare cgroups (generator.cpuset,
# k3d.cpuset) and nothing ever moved a process into either, so preflight's
# isolation check could pass while nothing was isolated. The check now reads
# the slice's and each container's cpuset.cpus as they are in force
# (experiments/harness/preflight.py `check_cpuset_isolation`).
#
# Mutates host state, so it only acts with --yes; without it the plan is
# printed and nothing is touched. Needs root.
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
usage: setup.sh <generator-cpu-list> <cluster-cpu-list> [--cluster NAME] [--yes]

  <generator-cpu-list>  e.g. "0-3"   (CPUs reserved for the load generator)
  <cluster-cpu-list>    e.g. "4-11"  (CPUs left for the k3d node containers)
  --cluster NAME        k3d cluster name (default: ktwin-thesis)
  --yes                 actually apply (default: print the plan only)

The lists must be disjoint and must not split a physical core between them
(an SMT sibling shares execution units); the script refuses otherwise.
EOF
  exit 1
}

if [[ $# -lt 2 ]]; then
  usage
fi

generator_cpus="$1"
cluster_cpus="$2"
shift 2
cluster="ktwin-thesis"
apply_for_real="false"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --cluster) cluster="${2:?--cluster needs a name}"; shift 2 ;;
    --yes) apply_for_real="true"; shift ;;
    *) usage ;;
  esac
done

problem="$(python3 - "${generator_cpus}" "${cluster_cpus}" <<'PYEOF'
import sys


def parse(spec):
    cpus = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start, end = part.split("-", 1)
            cpus.update(range(int(start), int(end) + 1))
        else:
            cpus.add(int(part))
    return cpus


a, b = parse(sys.argv[1]), parse(sys.argv[2])
if not a or not b:
    print("both CPU lists must be non-empty")
    sys.exit()
if a & b:
    print("generator and cluster CPU lists overlap on CPU(s): " + ",".join(map(str, sorted(a & b))))
    sys.exit()
for cpu in sorted(a):
    try:
        with open(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list") as fh:
            siblings = parse(fh.read().strip())
    except OSError:
        continue  # no topology on this host (e.g. macOS plan-only run)
    if siblings & b:
        print(f"generator CPU {cpu} shares a physical core with cluster CPU(s) "
              + ",".join(map(str, sorted(siblings & b))))
        sys.exit()
PYEOF
)"

if [[ -n "${problem}" ]]; then
  echo "error: ${problem}" >&2
  exit 1
fi

slice_unit="/etc/systemd/system/generator.slice"
printf 'plan:\n' >&2
printf '  write %s with AllowedCPUs=%s\n' "${slice_unit}" "${generator_cpus}" >&2
printf '  systemctl daemon-reload && systemctl enable --now generator.slice\n' >&2
printf '  docker update --cpuset-cpus %s <every container labelled k3d.cluster=%s>\n' "${cluster_cpus}" "${cluster}" >&2

if [[ "${apply_for_real}" != "true" ]]; then
  echo "not applying (pass --yes to actually run the steps above)" >&2
  exit 0
fi

if [[ "$(id -u)" -ne 0 ]]; then
  echo "error: needs root (writes a systemd unit and updates containers)" >&2
  exit 1
fi

mapfile -t containers < <(docker ps --filter "label=k3d.cluster=${cluster}" --format '{{.Names}}')
if [[ ${#containers[@]} -eq 0 ]]; then
  echo "error: no running containers labelled k3d.cluster=${cluster}" >&2
  exit 1
fi

cat > "${slice_unit}" <<EOF
# Written by experiments/configs/cpuset/setup.sh (ADR-0021). Load generators
# run in here via systemd-run --scope --slice=generator.slice.
[Unit]
Description=Thesis load generators, pinned away from the k3d cluster

[Slice]
AllowedCPUs=${generator_cpus}

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now generator.slice
# A running slice picks up a changed AllowedCPUs only on restart.
systemctl restart generator.slice

docker update --cpuset-cpus "${cluster_cpus}" "${containers[@]}" >/dev/null

echo "generator.slice: cpuset.cpus=$(cat /sys/fs/cgroup/generator.slice/cpuset.cpus)" >&2
for name in "${containers[@]}"; do
  echo "${name}: cpuset=$(docker inspect -f '{{.HostConfig.CpusetCpus}}' "${name}")" >&2
done
