#!/usr/bin/env bash
# Purpose: make every k3d node hold every image any pod could need, so the
# cluster survives a pod rescheduling to the other node after the VPN is off.
#
# Why this exists (bring-up-log.md, 26/09/2026): from the measurement
# machine's network Docker Hub, gcr.io and registry.k8s.io return 403, and
# images were pulled once through a VPN that must be off during measured
# runs. Each image ended up cached only on the node its pod first landed on,
# and both nodes carry identical labels, so any eviction or node restart
# could move a pod to a node that cannot pull its image.
#
# Copying between nodes locally does not work: k3s's containerd discards
# compressed layer blobs after unpacking, so `ctr images export` fails.
# Instead each missing image is pulled into the node that lacks it BY THE
# EXACT DIGEST the other node holds, then re-tagged under the name the pod
# spec uses. Pulling a tag instead would fetch whatever a rolling tag
# (bitnami/redis:latest, envoy:v1.37-latest) points to today, not what runs.
# The tag is applied under the literal name in the pod spec: containerd
# treats registry-1.docker.io and docker.io as different hosts.
#
# Default: report what is missing. --pull: fetch it (needs registry access,
# i.e. the VPN, and costs data: about 1.4 GB the first time on 26/09/2026).
#
# Having the images is not enough on its own. The first reboot test
# (bring-up-log.md, 26/09/2026) found two ways a cached cluster still went to
# the network after a restart, while in-cluster DNS was not yet answering:
#   - KEDA's release manifests set `imagePullPolicy: Always`, so its pods
#     re-pull on every restart even with the image cached;
#   - ktwin-operator rewrites each Knative Service when it restarts, which
#     creates a new revision, and Knative resolves a new revision's tag to a
#     digest against the registry. dev.local images are exempt by default;
#     ghcr.io (event-store) was not, and the cache held that image by digest
#     only, not under its tag.
# --harden fixes both (no registry access needed): pull policy IfNotPresent,
# ghcr.io added to Knative's registries-skipping-tag-resolving, and every
# tagged reference applied locally to the image the node already holds. The
# default check reports both hazards.
#
# Expected to remain after --pull, and harmless:
#   - knative eventing `mtping`: pingsource-mt-adapter runs 0/0, no
#     PingSource exists in this stack.
set -euo pipefail

cluster="ktwin-thesis"
do_pull="false"
do_harden="false"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --cluster) cluster="${2:?}"; shift 2 ;;
    --pull) do_pull="true"; shift ;;
    --harden) do_harden="true"; shift ;;
    *) echo "usage: offline-image-cache.sh [--cluster NAME] [--pull] [--harden]" >&2; exit 1 ;;
  esac
done

mapfile -t nodes < <(docker ps --filter "label=k3d.cluster=${cluster}" --filter "label=k3d.role" \
  --format '{{.Names}} {{.Label "k3d.role"}}' | awk '$2=="server"||$2=="agent"{print $1}')
[[ ${#nodes[@]} -ge 2 ]] || { echo "fewer than two k3d nodes; nothing to cross-cache" >&2; exit 0; }

needed="$(mktemp)"
trap 'rm -f "${needed}"' EXIT
{
  kubectl get pods -A -o go-template='{{range .items}}{{range .spec.initContainers}}{{.image}}{{"\n"}}{{end}}{{range .spec.containers}}{{.image}}{{"\n"}}{{end}}{{end}}'
  kubectl get deploy,statefulset,daemonset -A -o go-template='{{range .items}}{{range .spec.template.spec.initContainers}}{{.image}}{{"\n"}}{{end}}{{range .spec.template.spec.containers}}{{.image}}{{"\n"}}{{end}}{{end}}'
  kubectl get ksvc -A -o go-template='{{range .items}}{{range .spec.template.spec.containers}}{{.image}}{{"\n"}}{{end}}{{end}}'
  kubectl get twininterfaces -A -o go-template='{{range .items}}{{range .spec.service.template.spec.containers}}{{.image}}{{"\n"}}{{end}}{{end}}' 2>/dev/null || true
} | grep . | sort -u > "${needed}"

# Name containerd stores a reference under: short Docker Hub names are
# expanded, anything with a registry host is kept literally.
store_name() {
  local first="${1%%/*}"
  if [[ "$1" != */* ]]; then echo "docker.io/library/$1"
  elif [[ "${first}" == *.* || "${first}" == *:* || "${first}" == localhost ]]; then echo "$1"
  else echo "docker.io/$1"; fi
}
has() { docker exec "$1" crictl inspecti "$2" >/dev/null 2>&1; }
image_id() { docker exec "$1" crictl inspecti -o json "$2" | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"]["id"])'; }

missing=0 fixed=0 failed=0
for node in "${nodes[@]}"; do
  while read -r img; do
    has "${node}" "${img}" && continue
    source_node=""
    for other in "${nodes[@]}"; do
      [[ "${other}" != "${node}" ]] && has "${other}" "${img}" && { source_node="${other}"; break; }
    done
    missing=$((missing + 1))
    if [[ -z "${source_node}" ]]; then
      echo "MISSING on ${node}, on no node at all: ${img}"
      continue
    fi
    echo "MISSING on ${node} (cached on ${source_node}): ${img}"
    [[ "${do_pull}" == "true" ]] || continue

    src_id="$(image_id "${source_node}" "${img}")"
    repo="$(store_name "${img%@*}")"
    last="${repo##*/}"; [[ "${last}" == *:* ]] && repo="${repo%:*}"
    digest_ref="$(docker exec "${source_node}" crictl inspecti -o json "${img}" | python3 -c '
import json, sys
repo = sys.argv[1]
strip = lambda r: r.replace("docker.io/library/", "").replace("docker.io/", "")
digests = json.load(sys.stdin)["status"]["repoDigests"]
match = [d for d in digests if strip(d.split("@")[0]) == strip(repo)] or digests
print(match[0])' "${repo}")"
    if ! docker exec "${node}" crictl pull "${digest_ref}" >/dev/null; then
      echo "   pull failed: ${digest_ref}"; failed=$((failed + 1)); continue
    fi
    if [[ "${img}" != *@sha256:* ]]; then
      stored="$(docker exec "${node}" ctr -n k8s.io images ls -q | grep -F "@${digest_ref#*@}" | head -1)"
      docker exec "${node}" ctr -n k8s.io images tag --force "${stored}" "$(store_name "${img}")" >/dev/null
    fi
    if has "${node}" "${img}" && [[ "$(image_id "${node}" "${img}")" == "${src_id}" ]]; then
      echo "   ok: identical to ${source_node} (${src_id:7:12})"; fixed=$((fixed + 1))
    else
      echo "   FAILED: not resolvable under ${img}, or image id differs"; failed=$((failed + 1))
    fi
  done < "${needed}"
done
echo "missing=${missing} fixed=${fixed} failed=${failed}"

# Restart hazards: a cached image that is still fetched from the network.
hazards=0
while read -r kind ns name; do
  hazards=$((hazards + 1))
  echo "HAZARD ${kind} ${ns}/${name}: imagePullPolicy Always re-pulls on every restart"
  [[ "${do_harden}" == "true" ]] || continue
  kubectl -n "${ns}" get "${kind}" "${name}" -o json | python3 -c '
import json, sys
spec = json.load(sys.stdin)["spec"]["template"]["spec"]
ops = [{"op": "replace", "path": f"/spec/template/spec/{group}/{i}/imagePullPolicy", "value": "IfNotPresent"}
       for group in ("initContainers", "containers")
       for i, c in enumerate(spec.get(group, [])) if c.get("imagePullPolicy") == "Always"]
print(json.dumps(ops))' > /tmp/offline-cache-patch.json
  kubectl -n "${ns}" patch "${kind}" "${name}" --type=json --patch-file /tmp/offline-cache-patch.json >/dev/null && echo "   fixed"
done < <(kubectl get deploy,statefulset,daemonset -A -o json | python3 -c '
import json, sys
for item in json.load(sys.stdin)["items"]:
    spec = item["spec"]["template"]["spec"]
    if any(c.get("imagePullPolicy") == "Always" for c in spec.get("initContainers", []) + spec["containers"]):
        print(item["kind"].lower(), item["metadata"]["namespace"], item["metadata"]["name"])')

skip="$(kubectl -n knative-serving get cm config-deployment -o jsonpath='{.data.registries-skipping-tag-resolving}')"
if [[ ",${skip:-kind.local,ko.local,dev.local}," != *",ghcr.io,"* ]]; then
  hazards=$((hazards + 1))
  echo "HAZARD knative: a new revision of a ghcr.io image resolves its tag against the registry"
  if [[ "${do_harden}" == "true" ]]; then
    kubectl -n knative-serving patch cm config-deployment --type=merge \
      -p "{\"data\":{\"registries-skipping-tag-resolving\":\"${skip:-kind.local,ko.local,dev.local},ghcr.io\"}}" >/dev/null
    echo "   fixed"
  fi
fi

# With tag resolution skipped, each ksvc's tag must exist locally, not only
# the digest a past revision ran.
while read -r tagged; do
  for node in "${nodes[@]}"; do
    has "${node}" "${tagged}" && continue
    hazards=$((hazards + 1))
    echo "HAZARD ${node}: ${tagged} cached by digest only, not under its tag"
    [[ "${do_harden}" == "true" ]] || continue
    running="$(kubectl get pods -A -o go-template='{{range .items}}{{range .spec.containers}}{{.image}}{{"\n"}}{{end}}{{end}}' \
      | grep -F "${tagged%:*}@sha256:" | sort -u)"
    if [[ "$(grep -c . <<<"${running}")" != 1 ]]; then
      echo "   not fixed: need exactly one running digest of ${tagged%:*}, found: ${running:-none}"
      continue
    fi
    docker exec "${node}" ctr -n k8s.io images tag --force "${running}" "$(store_name "${tagged}")" >/dev/null && echo "   fixed: tagged ${running#*@}"
  done
done < <(kubectl get ksvc -A -o go-template='{{range .items}}{{range .spec.template.spec.containers}}{{.image}}{{"\n"}}{{end}}{{end}}' \
  | grep -v '@sha256:' | grep -v '^dev\.local/' | sort -u)
echo "restart hazards=${hazards}"
