#!/usr/bin/env bash
# Deploy campaign 2's changes onto a running bring-up cluster (ADR-0029/0030).
#
#   KUBECONFIG=~/.kube/config UPSTREAM=~/work/upstream \
#     bash src/manifests/platform/ktwin-bringup/deploy-campaign2.sh
#
# Prerequisites, done before this script (05/10/2026 on the measurement
# machine): the repository at the campaign 2 commit; the upstream clones with
# ktwin-smart-cities-services-completion-and-work.patch (after the nil-graph
# patch), then ktwin-smart-cities-services-startup-load.patch (ADR-0034), and operator patches 0001-0008 applied (0008, ADR-0032, adds
# spec.service.autoScaling.queueLengthTarget, so the CRD apply below matters); the images built
# with the same build script as the bring-up; kube-state-metrics v2.19.1
# loaded into the host's Docker (registry.k8s.io answers 403 from that
# network, so it was fetched elsewhere and `docker load`ed).
#
# Changes the cluster. Run between runs, never during one.
set -euo pipefail
: "${KUBECONFIG:?set KUBECONFIG to the dedicated cluster kubeconfig}"
UPSTREAM="${UPSTREAM:?set UPSTREAM to the directory holding the upstream clones}"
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
  dev.local/ktwin-thesis/forecaster:0.1.0
  registry.k8s.io/kube-state-metrics/kube-state-metrics:v2.19.1
)
echo "==> importing ${#images[@]} images into every node of ${CLUSTER}" >&2
k3d image import -c "${CLUSTER}" "${images[@]}"

# Patch 0007 adds spec.service.resources and bounds on parallelism; the
# TwinInterface CRD has a structural schema, so with the old CRD the API
# server would silently drop the resources block the overlays now write.
echo "==> TwinInterface CRD from the patched fork" >&2
kubectl apply --server-side --force-conflicts -k "${UPSTREAM}/ktwin-operator/config/crd"

echo "==> operator on the rebuilt image" >&2
kubectl -n ktwin-system rollout restart deployment/ktwin-controller-manager
kubectl -n ktwin-system rollout status deployment/ktwin-controller-manager --timeout=300s

echo "==> platform changes (ADR-0030)" >&2
kubectl apply -f "${PLATFORM}/ktwin-bringup/knative-config-patches.yaml"
kubectl apply -f "${PLATFORM}/ktwin-bringup/scylla-cluster.yaml"
kubectl apply -f "${PLATFORM}/prometheus-rules-odte.yaml"
kubectl apply -k "${PLATFORM}/kube-state-metrics"
# Redis: the same resources as redis-values.yaml, set on the StatefulSet the
# chart created, so no chart download is needed from this network.
kubectl -n ktwin set resources statefulset/ktwin-graph-redis-master \
  --requests=cpu=250m,memory=256Mi --limits=cpu=1,memory=512Mi

# FOUND LIVE 05/10/2026: eventing-rabbitmq's admission webhook treats a
# Trigger's filter as immutable ("Immutable fields changed: filter"), so the
# collector Triggers cannot be moved from ktwin.real.* to ktwin.completion.*
# by apply; the raw-event ones are deleted here and apply.sh recreates them.
echo "==> deleting collector Triggers still filtering raw events" >&2
kubectl -n ktwin get triggers -o jsonpath='{range .items[*]}{.metadata.name}={.spec.filter.attributes.type}{"\n"}{end}' |
  while IFS='=' read -r name type; do
    case "${name}:${type}" in
      odte-collector-*:ktwin.real.*) kubectl -n ktwin delete trigger "${name}" ;;
    esac
  done

echo "==> restarting twin pods so the rebuilt dev.local images run" >&2
# dev.local skips Knative's tag resolution (config-deployment default), so a
# new pod takes whatever the node holds under the tag: the image just imported.
kubectl -n ktwin delete pods -l serving.knative.dev/service --wait=false
kubectl -n ktwin delete pods -l ktwin/twin-interface --wait=false --ignore-not-found

echo "==> waiting for Scylla, Redis and kube-state-metrics" >&2
kubectl -n ktwin rollout status statefulset/ktwin-graph-redis-master --timeout=300s
kubectl -n ktwin rollout status deployment/kube-state-metrics --timeout=300s
kubectl -n ktwin wait --for=condition=Ready pod -l app.kubernetes.io/name=scylla --timeout=600s || true
echo "==> done; apply an arm with src/manifests/overlays/apply.sh before any run" >&2
