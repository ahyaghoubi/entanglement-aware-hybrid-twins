#!/usr/bin/env bash
# Deploy campaign 4's changes onto the running measurement cluster
# (ADR-0038, ADR-0039, operator patch 0009, services graceful shutdown).
#
#   KUBECONFIG=~/.kube/config UPSTREAM=~/work/upstream-c4 \
#     bash src/manifests/platform/ktwin-bringup/deploy-campaign4.sh
#
# Prerequisites (07/11/2026 on the measurement machine): this repository at
# the campaign 4 commit (~/work/c4); clean upstream clones in UPSTREAM with
# operator patches 0001-0009 (0001-0010 for the CPU budget scenario: see the
# optional section at the end) and the services patches nil-graph-fix,
# completion-and-work, startup-load and graceful-shutdown-and-completion-retry
# applied in that order; the images built by ~/work/build-c4.sh. Campaign 3's
# images are kept in the host's Docker as :campaign3-28bd1a0 (rollback below).
#
# Changes the cluster. Run between runs, never during one. Needs the
# author's sign-off: it replaces the operator, the EAC, the collector and the
# six service images, and changes kube-state-metrics (a platform component).
#
# ROLLBACK: retag each :campaign3-28bd1a0 image back to its campaign tag,
# re-run deploy-campaign2.sh's import and restart steps with
# UPSTREAM=~/work/upstream (campaign 3's patched clones), and apply the
# overlays with `apply.sh <arm> --profile campaign-3`.
set -euo pipefail
: "${KUBECONFIG:?set KUBECONFIG to the dedicated cluster kubeconfig}"
UPSTREAM="${UPSTREAM:?set UPSTREAM to the directory holding the campaign 4 upstream clones}"
CLUSTER="${CLUSTER:-ktwin-thesis}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
PLATFORM="${REPO}/src/manifests/platform"

images=(
  ktwin-operator:local
  dev.local/open-digital-twin/ktwin-device-service:0.1
  dev.local/open-digital-twin/ktwin-neighborhood-service:0.1
  dev.local/open-digital-twin/ktwin-parking-service:0.1
  dev.local/open-digital-twin/ktwin-parking-spot-service:0.1
  dev.local/open-digital-twin/ktwin-pole-service:0.1
  dev.local/open-digital-twin/ktwin-streetlight-service:0.1
  dev.local/ktwin-thesis/odte-collector:0.1.0
  dev.local/ktwin-thesis/eac:0.1.0
)
echo "==> importing ${#images[@]} images into every node of ${CLUSTER}" >&2
k3d image import -c "${CLUSTER}" "${images[@]}"

# ADR-0040 Decision 1: the PriorityClass the twin CPU budget is scoped to,
# and Knative's kubernetes.podspec-priorityclassname feature flag (merge
# patch; kubernetes.podspec-nodeselector stays enabled). REQUIRED before the
# operator with patch 0010 runs, budget or no budget: the campaign-4 overlay
# profile sets priorityClassName: ktwin-twin on every Twin Interface, and
# without these Knative's webhook rejects the serverless form and pod
# admission rejects microservice pods. The quota itself is applied per run by
# apply.sh <arm> --cpu-budget <quantity>.
# Rollback: an arm with --profile campaign-3 (priorityClassName: null), the
# flag back to "disabled", `kubectl delete priorityclass ktwin-twin`.
echo "==> PriorityClass ktwin-twin and Knative's priorityclassname flag" >&2
kubectl apply -f "${PLATFORM}/campaign4/priorityclass.yaml"
kubectl -n knative-serving patch configmap config-features --type merge \
  --patch-file "${PLATFORM}/campaign4/knative-config-features-priorityclass.yaml"
kubectl -n knative-serving get configmap config-features \
  -o jsonpath='{.data.kubernetes\.podspec-priorityclassname} {.data.kubernetes\.podspec-nodeselector}{"\n"}' >&2

# Patch 0009 adds spec.cutoverReplicas and spec.cutoverTimeoutSeconds; with
# the old structural schema the API server would silently drop both, and the
# EAC's SwitchMode would size nothing.
echo "==> TwinInterface CRD from the patched fork" >&2
kubectl apply --server-side --force-conflicts -k "${UPSTREAM}/ktwin-operator/config/crd"

# Patch 0009 also needs get/list/watch/patch on Knative Revisions and
# create/patch on events. Only the manager ClusterRole is applied, from the
# same kustomization (namePrefix ktwin-) the operator was deployed with.
echo "==> operator ClusterRole (patch 0009 rules)" >&2
kubectl kustomize "${UPSTREAM}/ktwin-operator/config/default" | python3 -c '
import sys
docs = sys.stdin.read().split("\n---\n")
# Top-level kind only: a ClusterRoleBinding carries "  kind: ClusterRole"
# (indented) in its roleRef, and the dry run on 07/11/2026 matched it too.
role = [d for d in docs if "kind: ClusterRole" in d.splitlines() and "  name: ktwin-manager-role" in d.splitlines()]
assert len(role) == 1, "expected exactly one ktwin-manager-role"
print(role[0])
' | kubectl apply -f -

echo "==> operator on the rebuilt image" >&2
kubectl -n ktwin-system rollout restart deployment/ktwin-controller-manager
kubectl -n ktwin-system rollout status deployment/ktwin-controller-manager --timeout=300s

# kube-state-metrics: the allowlist and RBAC now cover pod churn, readiness,
# requests, replicasets, unschedulable pods and resource quotas (ADR-0039
# Decision 3, findings items 27 and 62). EAC RBAC gains get on
# twininterfaces (mode read-back).
echo "==> kube-state-metrics and EAC RBAC" >&2
kubectl apply -k "${PLATFORM}/kube-state-metrics"
kubectl -n ktwin rollout status deployment/kube-state-metrics --timeout=300s
kubectl apply -f "${REPO}/src/manifests/eac/rbac.yaml"

echo "==> restarting twin pods so the rebuilt dev.local images run" >&2
kubectl -n ktwin delete pods -l serving.knative.dev/service --wait=false
kubectl -n ktwin delete pods -l ktwin/twin-interface --wait=false --ignore-not-found

echo "==> done; apply an arm with src/manifests/overlays/apply.sh (campaign 4 profile) before any run" >&2
