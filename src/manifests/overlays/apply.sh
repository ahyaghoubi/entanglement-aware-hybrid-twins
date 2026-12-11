#!/usr/bin/env bash
# Switch the live cluster to one system from the evaluation matrix.
#
#   apply.sh <system-id> [--profile campaign-4|campaign-3] [--cpu-budget <quantity>]
#            [--dry-run] [--namespace ktwin]
#
# --profile (or OVERLAY_PROFILE) picks which campaign's values the arm
# carries (systems.py's module docstring): campaign-4, the default, is
# overlays/<arm>/ (ADR-0038); campaign-3 is overlays/campaign-3/<arm>/, the
# values campaigns 2 and 3 ran with.
#
# --cpu-budget (or KTWIN_CPU_BUDGET) applies the optional namespace
# ResourceQuota in components/cpu-budget/ with that requests.cpu, the same in
# every arm; without it any such quota is deleted.
#
# The steps, in this order (findings item 51, 07/11/2026: the warm floors
# used to be reset while the previous arm's EAC was still running, free to
# write one back):
#
#   1. stop the previous arm's EAC: its Deployment is deleted, waiting for
#      its pod, in EVERY arm. An EAC arm gets a fresh one in step 6.
#   2. `kubectl patch --type=merge` over the six Twin Interfaces -- objects
#      created by the upstream ktwin-smart-cities-dtd repository. Kustomize
#      can only patch resources it also declares, and this repository does
#      not fork upstream demo data, so these are applied as what they are:
#      edits to somebody else's objects. See systems.py's module docstring.
#      Every patch states the replica bounds, the Knative target, the KEDA
#      queueLengthTarget and (campaign 4) a null spec.cutoverReplicas, so
#      nothing an earlier arm or its controller set survives the switch.
#   3. reset serverless warm floors (Revision min-scale) to each template's.
#   4. reset each twin ScaledObject's replica bounds to the arm's, undoing
#      any EAC SetReplicas the operator would otherwise preserve.
#   5. apply or remove the optional CPU budget.
#   6. `kubectl apply -k <overlay>` -- the additive layer this repository
#      owns (the ODTE Collector, and the EAC/forecaster where that arm has
#      them), plus their ConfigMaps; then restart what reads config once.
#
# and one step that only ever REMOVES:
#
#   7. components the target arm does not have are deleted. Every baseline
#      runs with NO EAC at all, not an EAC with its rules switched off: an
#      EAC that is running is an EAC whose CPU and memory land in the SUT's
#      cpuset, and docs/evaluation.md reports controller overhead separately
#      precisely so "Ours" is never credited with a saving its own
#      controller consumed. A baseline that quietly carried that cost would
#      understate it. The same argument applies to the forecaster.
#
#      This matters more than it looks: docs/evaluation.md's A/B/B/A
#      interleaving switches between arms repeatedly, on one cluster, within
#      a single randomisation block. Without step 7, the EAC from the
#      previous arm keeps running through the next one.
#
# NOT IDEMPOTENT IN ONE RESPECT, deliberately: `spec.executionMode` is an
# EAC-writable field, so applying an `ours-*` arm sets a STARTING mode and
# the controller may legitimately move it during the run. Re-applying
# mid-run would overwrite a real control decision with the arm's starting
# value. Apply between runs, never during one.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() {
  echo "usage: $(basename "$0") <system-id> [--profile campaign-4|campaign-3] [--cpu-budget <quantity>] [--dry-run] [--namespace <ns>]" >&2
  echo "" >&2
  echo "available systems (campaign-4; campaign-3 has the same less serverless-tuned):" >&2
  for d in "${HERE}"/*/; do
    [[ -f "${d}/kustomization.yaml" ]] && echo "  $(basename "${d}")" >&2
  done
  exit 1
}

[[ $# -ge 1 ]] || usage
system="$1"
shift

dry_run="false"
namespace="ktwin"
profile="${OVERLAY_PROFILE:-campaign-4}"
cpu_budget="${KTWIN_CPU_BUDGET:-}"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) dry_run="true"; shift ;;
    --namespace) namespace="${2:?--namespace needs a value}"; shift 2 ;;
    --profile) profile="${2:?--profile needs a value}"; shift 2 ;;
    --cpu-budget) cpu_budget="${2:?--cpu-budget needs a value}"; shift 2 ;;
    *) echo "error: unknown argument: $1" >&2; usage ;;
  esac
done

case "${profile}" in
  campaign-4) overlay="${HERE}/${system}" ;;
  campaign-3) overlay="${HERE}/campaign-3/${system}" ;;
  *) echo "error: unknown profile '${profile}' (campaign-4 or campaign-3)" >&2; exit 1 ;;
esac
if [[ ! -f "${overlay}/kustomization.yaml" ]]; then
  echo "error: no overlay for system '${system}' in profile '${profile}'" >&2
  usage
fi
if [[ -n "${cpu_budget}" && ! "${cpu_budget}" =~ ^[0-9]+(\.[0-9]+)?m?$ ]]; then
  echo "error: --cpu-budget must be a CPU quantity such as 2 or 1500m, got '${cpu_budget}'" >&2
  exit 1
fi

kubectl_args=()
server_dry_run=()
if [[ "${dry_run}" == "true" ]]; then
  # Server-side dry run: the API server validates and defaults the objects
  # for real and persists nothing. A client-side dry run would not catch a
  # schema rejection, which is most of what could go wrong here.
  kubectl_args+=(--dry-run=server)
  server_dry_run+=(--dry-run=server)
  echo "DRY RUN (server-side): nothing will be persisted" >&2
fi

echo "==> stopping the previous arm's EAC (profile ${profile})" >&2
# Foreground cascade: return only once its pod is gone, so it cannot write a
# warm floor, replica bound or mode while steps 2 to 4 reset them. bash 3.2
# (macOS) treats an empty array expansion as an unbound variable under
# `set -u`, so every expansion is guarded.
kubectl delete deployment eac --ignore-not-found -n "${namespace}" --cascade=foreground --wait=true \
  ${server_dry_run[@]+"${server_dry_run[@]}"} >&2

echo "==> patching Twin Interfaces" >&2
# Split the multi-document patch file and apply each document to its own
# object. `kubectl patch` takes one target at a time, so this cannot be a
# single `kubectl apply -f`: an apply would replace the whole spec and drop
# every DTDL-derived field the upstream repository put there.
patch_args=(--namespace "${namespace}")
[[ "${dry_run}" == "true" ]] && patch_args+=(--dry-run)
python3 "${HERE}/patch_twin_interfaces.py" "${overlay}/twin-interfaces.yaml" "${patch_args[@]}"

echo "==> resetting serverless warm floors to each template's (ADR-0035)" >&2
# The EAC sets a warm floor on the serving Revision's own min-scale
# annotation, so Knative rolls no new revision; that annotation outlives the
# run. Reset before every run, in every arm, or a floor left by an EAC arm
# would carry into the next run, ktwin-vanilla included.
reset_args=(--namespace "${namespace}")
[[ "${dry_run}" == "true" ]] && reset_args+=(--dry-run)
python3 "${HERE}/reset_warm_floors.py" "${reset_args[@]}"

echo "==> resetting ScaledObject replica bounds to the arm's (findings item 51)" >&2
python3 "${HERE}/reset_replica_bounds.py" "${overlay}/twin-interfaces.yaml" "${reset_args[@]}"

budget_name="ktwin-campaign-cpu-budget"
if [[ -n "${cpu_budget}" ]]; then
  echo "==> applying the CPU budget: requests.cpu ${cpu_budget} (components/cpu-budget)" >&2
  sed -e "s/\${REQUESTS_CPU}/${cpu_budget}/" -e "s/^  namespace: ktwin\$/  namespace: ${namespace}/" \
    "${HERE}/components/cpu-budget/resourcequota.yaml" \
    | kubectl apply -f - ${kubectl_args[@]+"${kubectl_args[@]}"} >&2
else
  echo "==> no CPU budget for this run: removing any left by a previous one" >&2
  kubectl delete resourcequota "${budget_name}" --ignore-not-found -n "${namespace}" \
    ${server_dry_run[@]+"${server_dry_run[@]}"} >&2
fi

echo "==> applying overlay ${system}" >&2
kubectl apply -k "${overlay}" ${kubectl_args[@]+"${kubectl_args[@]}"}

# Older overlays created collector Triggers for three aggregation/command
# interfaces. `kubectl apply` does not prune removed resources, so clear
# those legacy routes when switching to the three-publisher ODTE scope.
legacy_triggers=(
  odte-collector-city-pole
  odte-collector-ngsi-ld-city-offstreetparking
  odte-collector-s4city-city-neighborhood
)
delete_args=(--ignore-not-found -n "${namespace}")
[[ "${dry_run}" == "true" ]] && delete_args+=(--dry-run=server)
kubectl delete trigger "${legacy_triggers[@]}" "${delete_args[@]}" >/dev/null

echo "==> restarting components whose configuration this arm changed" >&2
# FOUND LIVE 12/09/2026, on the first real overlay application. A ConfigMap
# mounted as a volume does eventually update inside a running pod, but the
# collector and the EAC both read their config ONCE at start-up, so a pod
# that was already running keeps the previous arm's configuration
# indefinitely. Applying an overlay and then generating traffic against it
# produced exactly the symptom you would expect and would struggle to
# explain: events for interfaces the new config declares were rejected as
# unknown, because the process was still running the old arm's interface
# list. Nothing reported this as an error -- the collector counted them into
# ktwin_collector_events_unknown_interface_total, which is the intended
# loud failure for a genuinely unknown interface (ADR-0014) and exactly the
# wrong signal here.
#
# `kubectl rollout restart` is a no-op-ish (one pod replacement) for a
# component whose config did not change, and applying an arm is a
# between-runs operation anyway, so this restarts unconditionally rather
# than trying to detect a change. The EAC was recreated by step 6 with this
# arm's ConfigMap already in place, so it only needs to become ready.
for component in odte-collector eac forecaster; do
  if ! kubectl get deployment "${component}" -n "${namespace}" >/dev/null 2>&1; then
    continue
  fi
  if [[ "${dry_run}" == "true" ]]; then
    echo "    ${component}: would restart" >&2
    continue
  fi
  [[ "${component}" == "eac" ]] || kubectl rollout restart deployment "${component}" -n "${namespace}" >/dev/null
  kubectl rollout status deployment "${component}" -n "${namespace}" --timeout=180s >/dev/null
  echo "    ${component}: restarted and ready" >&2
done

echo "==> removing components this arm does not have" >&2
# See the header: a leftover EAC or forecaster does not merely sit idle, it
# consumes the SUT's own cpuset and can act on the interfaces under test.
overlay_has() { grep -qE "^  - (\.\./)+$1\$" "${overlay}/kustomization.yaml"; }

for component in eac forecaster; do
  if overlay_has "${component}"; then
    echo "    ${component}: present in this arm, kept" >&2
    continue
  fi
  args=(--ignore-not-found -n "${namespace}")
  [[ "${dry_run}" == "true" ]] && args+=(--dry-run=server)
  kubectl delete deployment "${component}" ${args[@]+"${args[@]}"} >&2 || true
  kubectl delete service "${component}" ${args[@]+"${args[@]}"} >&2 || true
done

echo "==> done: cluster is configured as '${system}' (profile ${profile})" >&2
echo "    verify with: kubectl get twininterfaces -n ${namespace} -o custom-columns=NAME:.metadata.name,MODE:.spec.executionMode,POLICY:.spec.scalingPolicy,TARGET:.spec.service.autoScaling.target,QLT:.spec.service.autoScaling.queueLengthTarget" >&2
