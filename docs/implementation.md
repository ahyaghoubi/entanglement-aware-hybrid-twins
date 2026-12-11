# Implementation plan

> Part of the [thesis documentation](README.md). Prev: [Methodology](methodology.md) · Next: [Evaluation](evaluation.md). Code lives in [`../src/`](../src/); how to run it is in [reproduction.md](reproduction.md).

## What exists today (22/09/2026)

The offline logic is built and verified, and the core cluster bring-up and live
integration have been exercised. The controlled campaign and a few optional
measurement extensions remain outstanding.

| Component | State |
|---|---|
| [`src/ktwin_common/`](../src/ktwin_common/) | Built, tested, and — via `odte_collector` below — genuinely exercised on a live cluster |
| [`src/odte_collector/`](../src/odte_collector/) | Built and tested against [ADR-0005](decisions/ADR-0005-odte-formula-resolved.md) Eqs. (1)–(11). The synthetic RQ1 harness passes (`make odte-validate`); the deployed collector has also passed the live-HTTP grid with exact T/R/ODTE recovery. The unconfigured-interface rejection path was confirmed with both HTTP 400 and its counter. See [bring-up-log.md](bring-up-log.md) for the live validation and its limits. |
| [`src/eac/`](../src/eac/) | Built, tested, and exercised live — MAPE-K loop with a pure policy core (hysteresis, cool-downs, burst guard, safety floors), Kubernetes executor, and dry-run executor |
| [`src/forecaster/`](../src/forecaster/) | Built, tested — seasonal-naive / Holt-Winters / moving-average with prediction intervals, burst guard, walk-forward backtesting, KEDA `metrics-api` endpoint |
| [`src/twin_services/`](../src/twin_services/) | Built, tested — echo service reporting `t_exec`; optional statistical anomaly detector |
| [`src/manifests/`](../src/manifests/) | Written, machine-validated offline, and substantially applied to a live cluster ([bring-up-log.md](bring-up-log.md)) — platform, CRD, collector, forecaster, EAC, Prometheus, and the live arm overlays have been exercised; golden `render/` files remain conformance specifications |
| [`src/operator_patch/`](../src/operator_patch/) | The *executionMode* rendering/blue-green-swap change (§1-§6), **all six steps**, is **implemented, envtest-conformance-tested, and verified against a live cluster** — `0003-execution-mode-and-blue-green-swap.patch`, applied on top of the two prerequisite patches (arm64 node-selector; local-dev registry and pull policy). Steps 5-6's drain-strategy choice (§7): a bounded grace period (`Spec.DrainGracePeriodSeconds`), defaulting to an explicitly-labelled placeholder, not a real measured dispatcher p99 (no Linux x86-64 machine yet, ADR-0015) — override it once one exists. A real live switch (11/09/2026) also surfaced and fixed two bugs in the already-shipped dual-run window itself (a Service-name collision with Knative's own placeholder Service; a `CreateOrUpdate` identity bug that reintroduced it) — see the file's own §8 |
| [`experiments/`](../experiments/) | Harness, matrix, scenarios and analysis pipeline built and tested; real collection and arm switching have been exercised with unavailable inputs reported honestly, but no valid measurement campaign has run |
| A measurement campaign | Not started. No result is claimed anywhere in this repository |

497 local tests cover the above (`make test`).

## Technology stack
| Concern | Choice | Why |
|---|---|---|
| Language (operator fork) | **Go** (Kubebuilder) | KTWIN is Go; the mode switch must be *rendered* by the operator, so this is where Go is unavoidable ([ADR-0004](decisions/ADR-0004-controller-and-hybrid-switching.md)) |
| Language (new components) | **Python 3.10+, standard library only** | The EAC only ever *expresses intent* (four merge patches since ADR-0034), the collector is an HTTP sink and the forecaster is small numerical code — none needs controller-runtime, and all three could be written and unit-tested immediately. Trade-offs recorded in [ADR-0013](decisions/ADR-0013-implementation-language-split.md) |
| Twin Services / ML | **Python** (+ KTWIN's own Go/Python SDKs where a twin service must speak KTWIN's conventions) | KTWIN ships a Python SDK; ML libs. The bundled sample services are stdlib-only so they run anywhere |
| Analysis pipeline | **Python, standard library only** | Reproducibility: the statistics must run on a bare interpreter years from now, with no package index. `scipy` is a test-only cross-check |
| Serverless runtime | **Knative** Serving/Eventing | KTWIN base |
| Event-driven autoscaling | **KEDA** (RabbitMQ scaler) | proactive queue-depth scaling (D2) |
| Broker | **RabbitMQ** (+ Topology Operator) | KTWIN base; MQTT/AMQP |
| Event store | **ScyllaDB** (fallback: single-node / Cassandra) | KTWIN base; RAM permitting |
| Graph cache | **Redis** | KTWIN base |
| Edge | **KubeEdge** / labelled nodes + `tc netem` | emulate cloud-to-edge |
| Observability | **Prometheus + Grafana** | KTWIN base; ODTE metrics |
| Energy | node ground-truth (IPMI/RAPL) + **Kepler**/**FaasMeter** cross-checks | see [evaluation.md](evaluation.md) |
| Local cluster | **k3d / kind** | single-machine multi-node |

## Repository layout for the code (`../src/`)
```
src/
  ktwin_common/    # shared, dependency-free helpers (CloudEvents, Prometheus,
                   # HTTP server/client, clocks) — the API every component uses
  odte_collector/  # Knative Trigger sink computing ODTE from event metadata
                   # (ADR-0009: the event stream, not the event store)
  eac/             # Entanglement-Aware Controller: MAPE-K loop, pure policy core
  forecaster/      # short-horizon predictor + burst guard + KEDA metrics-api
  twin_services/   # sample services incl. the optional anomaly-detection service
  manifests/       # CRD extension, golden renders, platform, RBAC, dashboards
  operator_patch/  # the Go change spec for the forked ktwin-operator
  tests/           # the offline test suite
```
Plus `../experiments/` for the matrix, scenarios, harness, configs and analysis
pipeline, and `../thesis/` for the manuscript.

Two departures from the layout originally planned here, both deliberate: there
is no `operator/` directory (the operator stays an upstream fork, so its change
lives as a specification plus conformance manifests rather than a copy of
someone else's tree), and no `sdk-ext/` (nothing so far needs an SDK addition —
if a twin service does, it appears then rather than as an empty promise).

## The Twin Interface CRD — coordinates verified
`dtd.ktwin/v0`, kind `TwinInterface`, plural `twininterfaces`. Read from source
on 02/09/2026: `+groupName=dtd.ktwin` in `api/dtd/v0/groupversion_info.go`,
corroborated by `PROJECT`, `config/crd/bases/dtd.ktwin_twininterfaces.yaml` and
the `dtd.ktwin/v0` sample in `config/samples/` of
`github.com/Open-Digital-Twin/ktwin-operator`. This matters because the EAC
patches that resource: the coordinates are configured in
`src/manifests/eac/configmap.yaml` and defaulted in `src/eac/execute.py`.
The API version is `v0`, so **re-check it when the repo is pinned in P1** — an
upstream bump would silently break every patch the controller issues.

## Reproducing KTWIN (P1) — concrete starting point
KTWIN is split across the **Open-Digital-Twin** GitHub org (≈37 repos; the `Summary` repo documents them; maintainers `julianowick` = Wickboldt and `FranciscoKnebel` — author of the dissertation already in our library). The pieces to clone for a local reproduction:

| Repo | Lang | Role |
|------|------|------|
| `ktwin-operator` | Go | the Operator (Twin Interface/Instance CRDs → runtime objects) — **the repo we fork/extend** |
| `ktwin-dispatchers` | Go | MQTT and CloudEvent dispatchers — **the ~350 req/s bottleneck tier (KEDA target)** |
| `ktwin-smart-cities-dtd` | — | DTDL/CRD files for the Smart City scenario (our workload definition) |
| `ktwin-smart-cities-services` | Go | sample Twin Service implementations |
| `ktwin-smart-cities-devices` | Go/Python | MQTT publisher devices (the load generator) — corrected from "Shell": both the actual repo and the bring-up on 03/09/2026 found real Go and Python publisher/subscriber binaries, no shell-only implementation |
| `ktwin-article` | — | the paper's experiment artefacts/configs (reference for reproducing baselines) |
| `ktwin-graph-cache` | Go | wraps the Redis "graph cache" (already named in the tech-stack table below) with an HTTP API (`ktwin-graph-store` Service, `/api/v1/twin-graph/<interface>`) that every Twin Service calls before processing an event — **missing from this table until 03/09/2026**, found only by tracing a real event end to end (see [bring-up-log.md](bring-up-log.md)); cloned, built and deployed the same day, alongside a real nil-pointer bug fix in `ktwin-smart-cities-services` this dependency's absence had been masking |

Repos last updated late-2024/early-2025 — **pin commit SHAs and component versions** (Knative, KEDA, RabbitMQ Topology Operator, ScyllaDB Operator) in P1; expect some version drift to resolve. The seven-repo list above is now believed complete for a one-neighbourhood reproduction, but was wrong (six, missing `ktwin-graph-cache`) until an actual event was traced through the whole pipeline — treat any repo list here as provisional until it, too, has been exercised end to end.

**Commit SHAs pinned (03/09/2026)**, all six repos cloned to `main`/`master` HEAD at clone time (dates confirm the "late-2024/early-2025" expectation above):

| Repo | SHA | Last commit date |
|------|-----|-------------------|
| `ktwin-operator` | `7e42566b109bd52fdb070dbbd4bc7d2a7d9bf831` | 27/12/2024 |
| `ktwin-dispatchers` | `eab9aaca00da01e85e6b4cd44ea106ab1cf98523` | 21/04/2024 |
| `ktwin-smart-cities-dtd` | `dd4d55b9702f6ada55f0e1f91f03a085526a818c` | 30/07/2024 |
| `ktwin-smart-cities-services` | `a2f585a723e42efc6357f8f7031ef7e9e7ff8a5a` | 21/05/2024 |
| `ktwin-smart-cities-devices` | `fc29a27c20ec03f4f9f647638e356976646bee08` | 20/05/2024 |
| `ktwin-article` | `09864924e063fbc29310c7df9a57159e2e0636a0` | 13/02/2025 |

Cloned into `.local/upstream/` (gitignored — see `docs/bring-up-log.md`'s kubeconfig-isolation entry for the reasoning behind keeping local machine state out of git; the same applies here: these are pinned by SHA above, not by committing someone else's repository into this one).

**`ktwin-operator`'s own `hack/` setup scripts read in full (03/09/2026)** before deploying anything, precisely to avoid inventing generic platform pieces (Redis, the RabbitMQ broker, the event store) that might not match what KTWIN itself expects. Findings that changed this thesis's own bring-up plan:
- KTWIN's own install (`docs/Install.md`) uses **Istio**, not Kourier — confirms, rather than contradicts, [bring-up-sprint.md](bring-up-sprint.md)'s deliberate deviation for the 24 GB laptop; Kourier is a resource trim against upstream's own default, not a guess.
- KTWIN requires the Knative feature flag `kubernetes.podspec-nodeselector: "enabled"` (`hack/knative-operator/config-features.yaml`, the only non-default flag it sets) and hardcodes `nodeSelector`/`nodeAffinity` on the label `ktwin-node: "core"` in its own RabbitMQ (`hack/brokers/rabbitmq-cluster/rabbitmq-cluster.yaml`) and Redis (`hack/redis/values.yaml`, both `master` and `replica`) manifests — a labelling convention independent of this thesis's own `tier=cloud`/`tier=edge` (ADR-0010). Applied both: the feature flag via a `config-features` ConfigMap patch, and `ktwin-node=core` alongside `tier=cloud` on every cloud-tier k3d node, so upstream KTWIN manifests and this thesis's own tier semantics are both schedulable without rewriting either.
- KTWIN's own `hack/setup-brokers.sh`/`hack/setup-scylla-db.sh` pin much older component versions than this thesis independently resolved above (RabbitMQ Cluster Operator v2.4.0, Topology Operator v1.10.3, cert-manager v1.11.1, `knative-sandbox/eventing-rabbitmq` v1.9.1 — note the org rename to `knative-extensions` since; ScyllaDB Operator v1.12.1, installed via Helm rather than raw manifests) — real version drift, exactly as anticipated. Decision: keep this thesis's independently-resolved, currently-supported pins (RabbitMQ 2.22.5/1.20.2, cert-manager 1.21.1, ScyllaDB Operator 1.22.0) rather than matching KTWIN's ~18-month-old ones, since those pins were chosen by the same "verify against what actually installs today" process this thesis applies everywhere else, and an 18-month-old operator would have materially worse arm64/current-Kubernetes support. **Reversal trigger:** if the newer operators render KTWIN's own broker/cluster manifests incompatibly (a real schema change, not just a version number), pin down to KTWIN's exact versions instead and record why.
- Redis is deployed via Helm (`bitnami/redis` chart, release `ktwin-graph-redis`, namespace `ktwin`, `architecture: replication` — 1 master + 2 replicas) — not something this thesis's own manifests define, confirming the decision to clone KTWIN before inventing a generic Redis instance.
- KTWIN's own `core.ktwin/v0` CRDs (`Gateway`, `MQTTTrigger`, `EventStore`, alongside the already-verified `dtd.ktwin/v0` `TwinInterface`/`TwinInstance`) render the actual event-store and dispatcher workloads from higher-level CRs (`hack/ktwin/resources/core_v0_eventstore.yaml`, `core_v0_mqtttrigger.yaml`) — the operator itself, once deployed, is what turns a ScyllaDB cluster into "the event store KTWIN uses," not a manifest this thesis writes directly. All of KTWIN's own resources live in namespace `ktwin` (`hack/pre-setup-ktwin.sh`), not `default`.

**Component versions resolved (03/09/2026)**, against each project's GitHub Releases API rather than an assumed number: k3d v5.9.0 (02/06/2026); RabbitMQ Cluster Operator v2.22.5 (24/08/2026); RabbitMQ Topology Operator v1.20.2 (24/08/2026); ScyllaDB Operator v1.22.0 (02/09/2026). All four confirmed multi-arch (amd64/arm64) via `docker manifest inspect` on 03/09/2026 — the one surprise: Docker Hub's `rabbitmqoperator/cluster-operator` repository is stale (last published tag 2.19.2, 11/03/2026), so the Cluster Operator must be pulled from `ghcr.io/rabbitmq/cluster-operator:2.22.5` instead, per that release's own manifest. Per-pin provenance and a ScyllaDB Operator reversal trigger are in [`src/manifests/platform/versions.env`](../src/manifests/platform/versions.env). The upstream KTWIN repositories are now cloned into `.local/upstream/` and pinned by SHA in the reproduction table above; they remain gitignored by design.

**RabbitMQ broker v4.3.4** is the Cluster Operator's own current default (no image was set explicitly when the broker was first applied) — now pinned explicitly in [`src/manifests/platform/ktwin-bringup/rabbitmq-cluster.yaml`](../src/manifests/platform/ktwin-bringup/rabbitmq-cluster.yaml) rather than left implicit, so a future operator bump cannot silently change it.

**Knative Eventing, Kourier and eventing-rabbitmq pinned (03/09/2026)**, to the same `knative-v1.22.1` release train as `KNATIVE_SERVING_VERSION` above, deliberately not the newer `v1.23.0` both projects have since shipped: Knative Eventing v1.22.1, Kourier v1.22.1, eventing-rabbitmq v1.22.1. Reasoning and a reversal trigger for the whole 1.22.x-vs-1.23.x question are in [`versions.env`](../src/manifests/platform/versions.env).

**k3s bumped to v1.35.5-k3s1 (03/09/2026)**, discovered the hard way: both k3d cluster configs had hardcoded `rancher/k3s:v1.30.4-k3s1` with no pin or ADR behind it, and Knative Serving v1.22.1 refuses to start against it (`controller` and `webhook` both crash-loop: "kubernetes version \"1.30.4+k3s1\" is not compatible, need at least \"1.34.0-0\""). k3s v1.35.5-k3s1 — k3d 5.9.0's own bundled default — is what both `k3d-cluster.yaml` and `k3d-cluster-minimal.yaml` now pin. Full story in [`versions.env`](../src/manifests/platform/versions.env) and [bring-up-log.md](bring-up-log.md).

**cert-manager added as a platform prerequisite (03/09/2026)**, not previously named anywhere: both RabbitMQ operators' release manifests create `cert-manager.io/v1` Certificate/Issuer objects for their own admission-webhook TLS certs (confirmed present even in the release assets with no certmanager suffix), and fail to reach `Ready` without it. Pinned cert-manager v1.21.1. Full story, including why this is about the operators' own webhooks rather than the RabbitMQ broker's TLS, in [`versions.env`](../src/manifests/platform/versions.env).

**Prometheus Operator added as a platform prerequisite (04/09/2026)**, also not previously named anywhere despite the collector's, forecaster's and EAC's own manifests already assuming it (`ServiceMonitor`/`PrometheusRule` CRDs; `eac/configmap.yaml`'s hardcoded `prometheus-operated.ktwin.svc.cluster.local:9090`) — this cluster had genuinely never had a Prometheus running on it before this date, confirmed by `kubectl get crd servicemonitors.monitoring.coreos.com` 404ing. Pinned Prometheus Operator v0.93.1 (10/08/2026, latest non-prerelease `prometheus-operator/prometheus-operator` release) and Prometheus v3.14.0 (18/08/2026, latest non-prerelease `prometheus/prometheus` release, set explicitly on the `Prometheus` CR rather than left to the operator's own bundled default, which turned out to be the older v3.13.1) — both confirmed multi-arch (amd64/arm64) via `docker manifest inspect`. The `Prometheus` CR is named `prometheus` and deployed into `ktwin` (not a separate `monitoring` namespace, where only the operator's own controller lives) specifically so the operator's auto-created governing Service, `prometheus-operated`, lands in `ktwin` and matches the EAC's config with zero changes needed there. Full story, including a real `runAsNonRoot`/non-numeric-image-user gotcha on the config-reloader sidecar, in [`versions.env`](../src/manifests/platform/versions.env) and [bring-up-log.md](bring-up-log.md).

**kube-state-metrics added as a platform component for campaign 2 (05/10/2026, [ADR-0029](decisions/ADR-0029-campaign-2-instrument-and-workload.md))**, approved by the author: kube-state-metrics v2.19.1 (latest release per a web search on 05/10/2026), deployed into `ktwin` with a metric allowlist ([`platform/kube-state-metrics/`](../src/manifests/platform/kube-state-metrics/)). It gives reaction time the desired replicas of the current arm's twin Deployments and lets cost queries join pods to their Twin Interface. Its multi-arch image is **not yet confirmed**: `registry.k8s.io` answered 403 from both machines without the VPN, so `docker manifest inspect` must be run through the VPN before it is deployed.

## Autoscaling wiring (from feasibility research; versions refreshed 03/07/2026)
- **Version pins (03/07/2026):** KEDA **v2.20.1** (08/06/2026); Knative Serving **v1.22.1** (02/06/2026); `autoscaler-keda` **v1.22.1** (02/06/2026, README still says alpha).
- **Microservice/worker mode:** plain Deployment + **KEDA** RabbitMQ ScaledObject (scale-to-zero capable; KEDA owns its HPA). Primary trigger `mode: QueueLength`; evaluate **`ExpectedQueueConsumptionTime`** (drain-time; HTTP management endpoint + `pollingInterval: 1`, `metricType: Value`) as the strongest reactive comparator — it is also a baseline in [evaluation.md](evaluation.md#baselines).
- **Serverless mode:** Knative Service (KPA, request/concurrency, scale-to-zero). Serving 1.22 adds `kn.revision.request.queued`/`.active` metrics — cheap EAC observables.
- **Optional unification:** `knative-extensions/autoscaler-keda` to drive a Knative Service from KEDA — **alpha, pin the version, match Serving 1.22.x**; keep the two-mode approach above as the reliable fallback (see [design.md](design.md#feasibility-notes-validated-against-knativekeda-docs-refreshed-03072026) and [ADR-0004](decisions/ADR-0004-controller-and-hybrid-switching.md)).

## Build order (incremental, each independently testable)

Order unchanged; the status column reflects that the software for steps 2–5 and
7–8 was written ahead of the cluster, so those steps reduce to wiring and
measuring rather than designing.

| # | Step | Status |
|---|------|--------|
| 1 | KTWIN running locally on k3d (reproduce 1 neighbourhood) → **baseline captured** | **Complete (M1, 12/09/2026).** Baseline reproduced and analysis plan pre-registered; laptop timings are not campaign results |
| 2 | ODTE Collector + Grafana panel (RQ1) | Collector, recording rules and dashboard exercised live; both the synthetic accuracy harness and generated live-HTTP RQ1 grid pass |
| 3 | KEDA queue-depth scaling for dispatchers (RQ3, attacks L1) | Queue-length and drain-time ScaledObjects exercised against live KEDA; the drain-time arm was compared in campaign 2 |
| 4 | `executionMode` CRD field + operator rendering + safe switch (RQ2) | CRD extension and operator rendering/blue-green swap built, envtest-tested, and live-verified, including the drain-and-remove-old-form steps on the bounded-grace-period strategy |
| 5 | EAC rule policy wiring ODTE+queue→actions (RQ2/RQ3, H2/H4) | Controller built, unit-tested, deployed, and live-exercised; the laptop run is functional evidence, not a performance result |
| 6 | Edge tier + placement action (RQ4) — scaled-back | Placement action implemented behind a flag; netem profiles and calibration script written. Contingent per [ADR-0006](decisions/ADR-0006-scope-lock.md) |
| 7 | Predictive layer (D2) and/or anomaly-detection service (D4) — time permitting | Forecaster, burst guard, backtester and anomaly service built. The predictive *claim* still has to be earned against the drain-time baseline ([ADR-0011](decisions/ADR-0011-rule-based-core-predictive-extension.md)) |
| 8 | Full scenario matrix + analysis | **Complete.** Four campaigns ran with the real generators on the measurement machine (29/09/2026 to 12/11/2026), each analysed under its registered plan |

The summary: the design, testable logic, bring-up, live integration and the
measurement campaigns are done. The scope-gated edge tier (step 6) was not
built; RQ4 remained outside the confirmatory campaigns.
