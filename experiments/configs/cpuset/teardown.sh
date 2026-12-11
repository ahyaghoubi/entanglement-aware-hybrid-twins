#!/usr/bin/env bash
# Purpose: undo setup.sh (ADR-0021): unpin the k3d node containers back to
# every present CPU, and stop, disable and remove generator.slice.
#
# Mutates host state, so it only acts with --yes; without it the plan is
# printed and nothing is touched. Needs root.
set -euo pipefail

usage() {
  echo "usage: teardown.sh [--cluster NAME] [--yes]" >&2
  exit 1
}

cluster="ktwin-thesis"
apply_for_real="false"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --cluster) cluster="${2:?--cluster needs a name}"; shift 2 ;;
    --yes) apply_for_real="true"; shift ;;
    *) usage ;;
  esac
done

slice_unit="/etc/systemd/system/generator.slice"
all_cpus="$(cat /sys/devices/system/cpu/present 2>/dev/null || echo '<every present CPU>')"
printf 'plan:\n' >&2
printf '  docker update --cpuset-cpus %s <every container labelled k3d.cluster=%s>\n' "${all_cpus}" "${cluster}" >&2
printf '  systemctl disable --now generator.slice; rm %s; systemctl daemon-reload\n' "${slice_unit}" >&2

if [[ "${apply_for_real}" != "true" ]]; then
  echo "not applying (pass --yes to actually run the steps above)" >&2
  exit 0
fi

if [[ "$(id -u)" -ne 0 ]]; then
  echo "error: needs root" >&2
  exit 1
fi

mapfile -t containers < <(docker ps --filter "label=k3d.cluster=${cluster}" --format '{{.Names}}')
if [[ ${#containers[@]} -gt 0 ]]; then
  docker update --cpuset-cpus "${all_cpus}" "${containers[@]}" >/dev/null
  echo "unpinned: ${containers[*]} -> ${all_cpus}" >&2
else
  echo "no running containers labelled k3d.cluster=${cluster}" >&2
fi

if [[ -f "${slice_unit}" ]]; then
  systemctl disable --now generator.slice || true
  rm -f "${slice_unit}"
  systemctl daemon-reload
  echo "removed generator.slice" >&2
else
  echo "already absent: ${slice_unit}" >&2
fi
