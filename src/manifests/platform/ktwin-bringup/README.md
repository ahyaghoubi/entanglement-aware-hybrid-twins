# KTWIN base-platform bring-up manifests (laptop-trimmed)

These are not vanilla KTWIN (each is trimmed for the 2-node, 24 GB
development laptop — `docs/bring-up-sprint.md`'s minimal profile) and they
are not this thesis's own additive layer either (that is
[`../../collector/`](../../collector/) and [`../../eac/`](../../eac/)).
This is the missing middle: the actual Kubernetes objects that make
upstream KTWIN's own base platform run on this specific bring-up, extracted
from the live cluster on 03/09/2026 after being applied by hand — see
[`../../../../docs/bring-up-log.md`](../../../../docs/bring-up-log.md) for
the full narrative, including every bug found getting here. Before this
work, none of this existed as files; it lived only as `kubectl apply -f -`
heredocs in a terminal session, which is not reproducible by anyone who
was not in that session.

## What is and is not here

Here: a single-node Scylla database and KTWIN event-store schema, the RabbitMQ broker (with the MQTT plugin the device simulator needs),
a real non-`guest` RabbitMQ user for anonymous MQTT, the Knative↔RabbitMQ
Broker wiring, two Knative ConfigMap keys KTWIN's own platform needs, the
`ktwin-graph-store` Deployment/Service/RBAC every Twin Service calls before
processing an event, and the source patches (below) to the Smart City
services and scenario: the nil-graph and dev.local image patches were
necessary to get a real event through without errors, the other three are the
thesis instrument, workload and pod lifecycle.

Not here, because they are either upstream KTWIN's own committed files
(pinned by commit SHA, not copied) or genuinely separate build artefacts:

- `ktwin-operator`'s own CRDs and controller Deployment — apply via
  `kubectl apply -k config/crd` / `config/default` from the pinned clone;
  see [`../../../operator_patch/README.md`](../../../operator_patch/README.md)
  for the complete `0001`–`0010` patch chain, applied in sequence. The
  initial arm64 and local-image fixes are followed by execution-mode,
  scaling-policy, microservice Trigger-port, cutover-floor, Trigger
  parallelism and twin resources, microservice floor and KEDA signals, sized
  cutover and timeout, and (campaign 4) twin pod priority class changes.
- The Smart City scenario's `TwinInterface`/`TwinInstance` CRs — apply
  directly from the pinned `ktwin-smart-cities-dtd` clone, **with**
  [`ktwin-smart-cities-dtd-dev-local-images.patch`](ktwin-smart-cities-dtd-dev-local-images.patch)
  applied first (see "Knative image tags" below for why); the exact
  historical six-interface/six-instance minimal set is named in
  `docs/bring-up-log.md`'s scenario-deployment entry. The current campaign
  uses the 24-instance one-neighbourhood graph in
  `experiments/scenarios/smart-city-1n-instances.json`.
- The `ktwin-operator`, `ktwin-dispatchers`, `ktwin-smart-cities-services`
  and `ktwin-graph-cache` container images — built locally from the pinned
  clones (`docs/implementation.md`'s commit-SHA table), not distributed as
  files. `ktwin-smart-cities-services` needs four patches applied before
  building, in this order (see below):
  [`ktwin-smart-cities-services-nil-graph-fix.patch`](ktwin-smart-cities-services-nil-graph-fix.patch),
  [`ktwin-smart-cities-services-completion-and-work.patch`](ktwin-smart-cities-services-completion-and-work.patch),
  [`ktwin-smart-cities-services-startup-load.patch`](ktwin-smart-cities-services-startup-load.patch)
  and
  [`ktwin-smart-cities-services-graceful-shutdown-and-completion-retry.patch`](ktwin-smart-cities-services-graceful-shutdown-and-completion-retry.patch).

## Source patches, and why they were necessary

**`ktwin-smart-cities-services-nil-graph-fix.patch`** — every Twin Service
calls `ktwingraph.LoadTwinGraphByInterfaces` before processing an event,
which calls `ktwin-graph-store`'s API and, on a `404` (the *normal* response
for any twin instance with no graph data cached yet, not an edge case),
returns `(nil, nil)` — no error, but a `nil` `*TwinGraph` that the caller
then dereferences unconditionally. Every real event, on a freshly deployed
`ktwin-graph-store`, panics the handler. Fixed with a three-line nil check
at the one call site. Apply this patch to `ktwin-smart-cities-services`
before building any of its six service images — all six import the same
shared package.

**`ktwin-smart-cities-services-completion-and-work.patch`** (ADR-0029,
applied after the nil-graph patch) — the thesis instrument and workload. A
twin announces each real event it has finished with a
`ktwin.completion.<interface>` CloudEvent carrying the producer's time and the
completion time, which is what the ODTE Collector measures since campaign 2;
events routed to a service only for aggregation are skipped and not
announced. It also adds the synthetic per-event work (`work_ms` in the
payload, else `WORK_MS`), which gives one replica a known capacity.

**`ktwin-smart-cities-services-startup-load.patch`** (ADR-0034, applied
after the nil-graph and completion-and-work patches) — the services loaded
their twin graph lazily, on the first event, so the readiness probe passed
before a twin could work and a cold start served its first event late.
`server.StartServerWarm` loads the graph before the server listens; the
five services that load a graph (parking spot, parking, pole, neighbourhood,
air quality) call it. No delay is added: the cold start now contains the
real load and nothing else. On a failed load the service starts anyway and
loads on the first event, as before.

**`ktwin-smart-cities-services-graceful-shutdown-and-completion-retry.patch`**
(campaign 4, campaign-4-findings items 16 and 50, applied after the other
three) — the services' half of the microservice pod lifecycle in operator
patch 0009 ([`../../../operator_patch/README.md`](../../../operator_patch/README.md)
§14c): a graceful shutdown on SIGTERM (up to 25 s for in-flight requests) and
retried completion events. The same code runs in both forms.

**`ktwin-smart-cities-dtd-dev-local-images.patch`** — see "Knative image
tags" immediately below; without it, a locally-rebuilt fix to the patch
above has no effect on what's actually running.

## Knative image tags: a plain Deployment is not a Knative Service

This tripped up verifying the fix above and is worth stating generally,
because it will recur for any future Knative `Service` in this bring-up
(this thesis's own EAC/Collector included, if either is ever deployed as
one): a plain `Deployment`'s `imagePullPolicy` is the *only* thing deciding
whether a node re-pulls an image, so pointing one at a locally-built image
under any tag and setting `imagePullPolicy: IfNotPresent` (as done for
`ktwin-operator`'s dispatchers and `ktwin-graph-store` here) is sufficient.
A Knative **`Service`**, however, has its own separate mechanism: on every
change, its admission webhook resolves the image *tag* to a *digest* by
querying whatever registry the tag's hostname implies, and bakes that
resolved digest into the (immutable) Revision — `imagePullPolicy` never
enters into this step at all. Rebuilding and re-`k3d image import`-ing an
image under a tag like `ghcr.io/open-digital-twin/ktwin-pole-service:0.1`
(a *real*, reachable registry) does nothing: the webhook resolves that tag
against the real ghcr.io on every apply, ignoring whatever the local node
happens to have cached under the same tag, and the Revision keeps running
whatever ghcr.io actually publishes.

The fix is the same `dev.local/...` convention `ktwin-operator` already
uses for its own local-dev path: Knative Serving's `config-deployment`
ConfigMap ships `registries-skipping-tag-resolving:
"kind.local,ko.local,dev.local"` **as its own default**, confirmed directly
against this cluster's ConfigMap — no patch needed for that part. Retagging
the six service images under `dev.local/open-digital-twin/...` and pointing
the DTD `TwinInterface` files at that prefix
(`ktwin-smart-cities-dtd-dev-local-images.patch`) made Knative skip
resolution and defer to the node's own (already-imported) image, exactly
like a plain Deployment would.

**Symptom if this bites again:** a Twin Interface's `Ready: True` and a pod
genuinely `Running`, but `status.containerStatuses[].imageID` on that pod
does not match the digest of what was just built locally
(`docker image inspect <tag> --format='{{.Id}}'`) — that mismatch is the
tell, not any error Kubernetes surfaces on its own.

## Prerequisites

1. k3d cluster from [`../k3d-cluster-minimal.yaml`](../k3d-cluster-minimal.yaml)
   (already sets `ktwin-node=core` on both nodes and disables Traefik).
2. Knative Serving core + Kourier, at the versions in
   [`../versions.env`](../versions.env).
3. cert-manager, the RabbitMQ Cluster Operator and Messaging Topology
   Operator, and the current `eventing-rabbitmq` release — all at the
   versions in `../versions.env`; cert-manager specifically because both
   RabbitMQ operators' own release manifests need it for their admission
   webhooks (found the hard way — see `versions.env`'s `CERT_MANAGER_VERSION`
   entry).
4. The `ktwin` namespace (`kubectl create namespace ktwin`).
5. `ktwin-graph-redis` (Helm: `bitnami/redis`, `architecture: standalone`
   for this laptop trim — see `docs/bring-up-log.md`'s Redis entry for why
   the chart's own `values.yaml` cannot be used unmodified) — needed before
   `graph-store.yaml`.
6. Scylla Operator v1.22.0 for `scylla-cluster.yaml`; the event-store image
   uses `scylla-client.ktwin.svc.cluster.local` and keyspace `ktwin`.

## Apply order

```sh
kubectl apply -f knative-config-patches.yaml
kubectl apply -f scylla-cluster.yaml
kubectl wait -n ktwin --for=condition=Available --timeout=600s scyllacluster/scylla
# From this directory, after the Scylla pod is Ready:
kubectl exec -n ktwin -i scylla-us-east-1-us-east-1a-0 -c scylla -- cqlsh < scylla-schema.cql
kubectl apply -f rabbitmq-cluster.yaml
kubectl wait --for=condition=AllReplicasReady --timeout=180s \
  rabbitmqcluster/rabbitmq -n ktwin
kubectl apply -f rabbitmq-mqtt-user.yaml
kubectl apply -f rabbitmq-broker.yaml
kubectl wait --for=condition=Ready --timeout=120s broker/ktwin -n ktwin
kubectl apply -f graph-store.yaml   # after ktwin-graph-redis and ktwin-operator's CRDs (RBAC needs twininstances)
```

Then continue with `ktwin-operator`'s CRDs/controller and the Twin
Interface CRs (**with `ktwin-smart-cities-dtd-dev-local-images.patch`
applied first** — see "Knative image tags" above), in the order
`docs/bring-up-log.md` actually followed them.

If RabbitMQ is restarted after `mqtt-dispatcher` is running, check
`mqtt-dispatcher-queue` before load. On 24/09/2026 its consumer did not
reconnect after the broker resource change; 8,700 acknowledged MQTT
publications sat in that queue. `kubectl -n ktwin rollout restart
deployment/mqtt-dispatcher` restored the consumer. The rehearsal
`service_delivery.py --preflight` and the real campaign driver now reject an
empty consumer count or old ingress backlog.

The Scylla files were added on 24/09/2026 after a full Smart City rehearsal
showed that the event store's configured database had been removed after its
initial smoke test. Both the off-street command and streetlight services
received events, but their event-store lookups returned HTTP 500; the queues
then filled their 100 unacknowledged slots. The schema follows
`Open-Digital-Twin/ktwin-event-store`'s `digitaltwin/alphaAPI` branch at
`7e6929b058c416a6174e200e133a3cdd45a73843`, without its sample factory
rows. NetworkTopologyStrategy and disabled tablets replace that branch's
obsolete SimpleStrategy keyspace definition for Scylla 2026.2.5. After
installation, unseen twins returned HTTP 404 and a 65-second MQTT pilot
left the parking, streetlight and off-street queues empty while event-store
lookups returned persisted streetlight and off-street events.

## Verifying it actually works, not just that it applied

Every step above was checked against real behaviour, not just a `Ready`
condition — worth repeating after any change:

```sh
# Anonymous MQTT round-trip
kubectl run mqtt-smoke --rm -i --restart=Never --image=eclipse-mosquitto:2.0 -n ktwin -- \
  sh -c "mosquitto_sub -h rabbitmq -p 1883 -t 'smoke' -C 1 -W 8 & sleep 1; \
         mosquitto_pub -h rabbitmq -p 1883 -t 'smoke' -m 'it-works'; wait"

# A real CloudEvent through the broker (expect 202, then check whatever
# Trigger/subscriber you have wired to the "ktwin" broker). A Trigger's
# filter matches Ce-Type EXACTLY -- for a Twin Interface that is
# "ktwin.real.<interface>" with NO instance suffix (`kubectl get trigger
# <interface> -n ktwin -o jsonpath='{.spec.filter}'` to check); the instance
# is carried in the payload/source, not the type used for routing. Sending
# "ktwin.real.<interface>.<instance>" (the MQTT *topic* convention, not the
# CloudEvent *type* the dispatcher chain produces) silently matches no
# Trigger and the message is simply dropped, no error anywhere -- learned by
# guessing wrong here, not documented upstream.
kubectl run curl-event --rm -i --restart=Never --image=curlimages/curl:8.10.1 -n ktwin -- \
  curl -s -m 10 -X POST "http://ktwin-broker-ingress.ktwin.svc.cluster.local" \
    -H "Ce-Id: smoke-1" -H "Ce-Specversion: 1.0" -H "Ce-Type: ktwin.real.<interface>" \
    -H "Ce-Source: readme" -H "Content-Type: application/json" -d '{"msg":"ok"}'

# ktwin-graph-store itself
kubectl run curl-graph-store --rm -i --restart=Never --image=curlimages/curl:8.10.1 -n ktwin -- \
  curl -s -m 10 http://ktwin-graph-store.ktwin.svc.cluster.local/health
```

The real, end-to-end proof this whole chain works used a real device rather
than hand-crafted curl: `ktwin-smart-cities-devices`' own
`parking-spot-device` publisher, MQTT → RabbitMQ → dispatchers → Broker →
Trigger → the `ngsi-ld-city-parkingspot` Twin Service, cold-starting from
zero and processing the event without a crash. Full transcript in
`docs/bring-up-log.md`.
