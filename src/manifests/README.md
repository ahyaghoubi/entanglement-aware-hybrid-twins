# src/manifests/ -- Kubernetes deployment layer

**Current status (22/09/2026):** `platform/k3d-cluster-minimal.yaml` and
`platform/ktwin-bringup/` have been applied for real, and the platform,
`crd/`, `collector/`, `eac/`, `forecaster/`, Prometheus path, and live arm
overlays have been exercised on the development cluster — see
[`docs/bring-up-log.md`](../../docs/bring-up-log.md). `render/` remains specification only, by design (see item 4
below): it is a conformance target for the operator, never meant to be
applied directly. The complete campaign still requires the real load
generators and a Linux x86-64 measurement machine.

Every manifest here is reviewed for internal consistency, cross-checked
against the real Python source and the real upstream `ktwin-operator`
repository, and machine-validated offline by `src/tests/test_manifests.py`.
`platform/`'s cluster-topology and version-pin files, the additive component
manifests, and the live arm overlays have also been validated by application;
the golden `render/` files remain conformance data rather than deployed
resources.

## CRD group verification

**RESOLVED, not a placeholder.** The Twin Interface CRD's real API
group/version/plural was established by fetching
`github.com/Open-Digital-Twin/ktwin-operator` directly on **02/09/2026**:

- `api/dtd/v0/groupversion_info.go`: `// +groupName=dtd.ktwin` and
  `GroupVersion = schema.GroupVersion{Group: "dtd.ktwin", Version: "v0"}`
  <https://raw.githubusercontent.com/Open-Digital-Twin/ktwin-operator/main/api/dtd/v0/groupversion_info.go>
- `PROJECT`: `group: dtd`, `domain: ktwin`, `version: v0`, `kind: TwinInterface`
  <https://raw.githubusercontent.com/Open-Digital-Twin/ktwin-operator/main/PROJECT>
- `config/crd/bases/dtd.ktwin_twininterfaces.yaml` (filename confirms the
  plural) and `config/rbac/dtd_twininterface_editor_role.yaml`
  (`apiGroups: [dtd.ktwin]`, `resources: [twininterfaces]`), both listed via
  the GitHub Git Trees API:
  <https://api.github.com/repos/Open-Digital-Twin/ktwin-operator/git/trees/main?recursive=1>
- `config/samples/dtd_v0_twininterface.yaml`: `apiVersion: dtd.ktwin/v0`
  <https://raw.githubusercontent.com/Open-Digital-Twin/ktwin-operator/main/config/samples/dtd_v0_twininterface.yaml>

**Result: `apiVersion: dtd.ktwin/v0`, `kind: TwinInterface`, plural
`twininterfaces`.** This is used everywhere in this package
(`src/manifests/crd/`, `src/manifests/eac/configmap.yaml`'s
`kubernetes.api` override, `src/manifests/eac/rbac.yaml`,
`src/operator_patch/README.md`).

**This is DIFFERENT from `src/eac/execute.py`'s hard-coded default**
(`K8sApiConfig.twin_interface_group = "ktwin.dev"`,
`twin_interface_version = "v1"`), which that file's own docstring already
flags as "a working assumption ... pending the ktwin-operator CRD
manifest." That assumption is now known to be wrong. This package cannot
edit `src/eac/execute.py` (out of its assigned paths — see the task that
produced this directory). `src/manifests/eac/configmap.yaml` overrides the
group/version at the config-loading call site
(`eac/__main__.py::_build_runtime`) so the EAC, as deployed by these
manifests, targets the correct group regardless — **but `execute.py`'s own
default should still be corrected by whoever next patches the EAC**, so
that a deployment which forgets to pass this ConfigMap does not silently
target a nonexistent API group. Flagged prominently here and in this
package's final report; not fixed in this package's own commit.

## Directory map and apply order

Nothing below is meant to be `kubectl apply -f`'d as a first cluster
action -- KTWIN's own base platform (Knative, Eventing, RabbitMQ + Topology
Operator, the *unmodified* `ktwin-operator`) is a prerequisite this package
does not provide (see `docs/implementation.md` "Reproducing KTWIN (P1)").
Given that base is already running, the additive order is:

1. **`crd/`** -- the Twin Interface CRD's additive schema. Apply
   `twininterface-crd-patch.yaml` (via kustomize, against the real upstream
   base CRD) once the fork exists; `twininterface-crd-standalone.yaml` is
   for reviewing/testing the new fields' shape in isolation before the fork
   exists, or for any consumer that does not have the upstream base. See
   "Which CRD file to use when" below.
2. **`platform/`** -- `k3d-cluster.yaml` (if provisioning the testbed from
   scratch; this is the full ADR-0010 six-node-capped cloud/edge topology)
   or `k3d-cluster-minimal.yaml` (1 server + 1 agent, no edge tier yet --
   the trim `docs/bring-up-sprint.md` calls for through M1 and Tier 2 on the
   24 GB laptop; switch to the full file only for Tier 3's placement work),
   `versions.env` (source this before anything else that needs a
   pinned version number), `prometheus-rules-odte.yaml`,
   `grafana-dashboard-odte.json` (both need `monitoring.coreos.com` CRDs
   and a running Prometheus/Grafana already, per `docs/evaluation.md`
   "Testbed"), and `platform/ktwin-bringup/` -- the RabbitMQ broker, a real
   MQTT user, the Knative↔RabbitMQ Broker wiring, two Knative ConfigMap
   patches, `ktwin-graph-store`, and two source patches to upstream repos
   (a real nil-pointer bug in `ktwin-smart-cities-services`; Knative's
   image-tag-resolution behaviour, in `ktwin-smart-cities-dtd`) KTWIN's own
   base platform needs, all laptop-trimmed and all
   genuinely applied on 03/09/2026 (its own README has the apply order and
   verification commands).
3. **`collector/`**, **`eac/`** and **`forecaster/`** -- ConfigMap (collector
   and EAC only; the forecaster needs none, its CLI defaults are enough for
   bring-up), ServiceAccount, RBAC (EAC only), Deployment, Service,
   ServiceMonitor, then (collector only) the Knative Triggers. Order does
   not matter between the three: the collector and forecaster both have no
   RBAC because they make zero Kubernetes API calls (see each one's own
   `serviceaccount.yaml` comment), and the EAC's `forecaster.base_url`
   config (`eac/configmap.yaml`) is read lazily per monitor pass, so the EAC
   tolerates the forecaster not existing yet or being deployed after it --
   `eac/monitor.py::collect_snapshot` isolates each source's failure.
4. **`render/`** -- NOT applied directly by an operator. These are the
   **golden conformance files** the forked operator (`src/operator_patch/`)
   must reproduce for the example Twin Interface `airq`; they exist to pin
   required behaviour in data before the Go is written (ADR-0013 item 1),
   not to be deployed as static manifests. If you ever DO apply one by hand
   for manual testing, apply at most one variant per {serverless,
   microservice} pair at a time -- `serverless-knative-service.yaml` and its
   `-warm-path.yaml` sibling share `metadata.name: airq` (they are alternate
   renderings of the same logical object, never simultaneous), and
   `microservice-scaledobject.yaml`/`forecast-scaledobject.yaml` likewise
   share `metadata.name: airq-scaledobject`.

## Which CRD file to use when

- **`twininterface-crd-standalone.yaml`**: a self-contained CRD carrying
  ONLY the new fields (`spec.executionMode`/`.odteTargets`/
  `.placementPolicy`, `status.observedExecutionMode`/`.lastModeSwitchTime`/
  `.conditions`), with `x-kubernetes-preserve-unknown-fields: true`
  covering everything upstream already has. Use this to review, unit-test,
  or admission-test the new fields' shape in complete isolation, or in any
  context that does not have the real upstream 575 KB generated schema
  available. **Do not use this as the CRD in a real deployment that also
  needs the existing DTDL-derived fields (`spec.properties`, `.commands`,
  etc.) validated** — this file does not validate them at all (the escape
  hatch accepts anything).
- **`twininterface-crd-patch.yaml`**: a kustomize **JSON6902** patch (a list
  of `add` operations, not a strategic-merge CRD fragment — corrected
  03/09/2026, see the file's own header) that grafts the same new fields
  onto the REAL upstream base CRD once `ktwin-operator` is cloned. Use this
  for the actual fork's `config/crd/kustomization.yaml` wiring (exact
  `patches:`+`target:` stanza given in the file's own header comment,
  verified against a real `kubectl kustomize config/crd` render on
  03/09/2026) — this is the file that keeps the existing DTDL schema's
  validation intact. A strategic-merge version of this same patch was
  applied first and looked correct on inspection, but a real render proved
  it silently replaces the entire `properties.spec.properties` map instead
  of adding to it, dropping every existing DTDL field
  (`id`/`relationships`/`service`/...) — see
  [`docs/bring-up-log.md`](../../docs/bring-up-log.md)'s CRD-extension
  entry. Caught by the dry render before it ever touched a live cluster.

## Baselines vs. the system under test

Every render/ file is a golden conformance target for something the
*operator* renders, EXCEPT:

- **`render/drain-time-scaledobject.yaml`** is explicitly the strongest
  **reactive baseline** (`docs/evaluation.md` Baselines #5:
  "KEDA RabbitMQ `ExpectedQueueConsumptionTime` ... the predictive layer
  must beat KEDA's strongest built-in policy, not a bare queue-length
  strawman"). It is applied directly by the evaluation harness for
  comparison runs, never rendered by the operator, and never touched by
  the EAC (`eac/plan.py` has no rule that manages this specific object).
  Its header comment repeats this in capitals so it cannot be mistaken for
  part of "Ours".
- **`render/forecast-scaledobject.yaml`** is the **predictive variant**
  ("Ours-predictive", `docs/evaluation.md` Baselines #7) — part of the
  system under test, but a *variant* of `microservice-scaledobject.yaml`
  ("Ours-rule"), not a separate baseline; both realise `executionMode:
  microservice`, differing only in which KEDA trigger set is rendered.

Everything under `collector/` and `eac/` is infrastructure shared by every
arm of the evaluation (the ODTE Collector measures every arm identically;
the EAC only acts for the "Ours-*" arms and is simply not deployed, or
deployed with `--dry-run`, for the baseline arms) — neither is itself a
baseline or a treatment.

## Scrape configuration: ServiceMonitor vs. annotations

**Chosen: `ServiceMonitor`** (`collector/servicemonitor.yaml`,
`eac/servicemonitor.yaml`), not `prometheus.io/scrape`-style annotations.
Justification, not just a default: `ktwin-operator`'s own
`config/prometheus/monitor.yaml` (fetched 02/09/2026 from the upstream
repo) is already a `kind: ServiceMonitor` scraping the controller-manager's
own `/metrics`. The base platform this thesis extends therefore already
depends on the prometheus-operator CRDs being installed; introducing
annotation-based scraping for just these two new components would add a
second, inconsistent discovery mechanism alongside the one upstream
already uses, for no offsetting benefit. Both `ServiceMonitor`s here use a
named container port (`http` / `http-metrics`) matching the corresponding
`Service`'s own named port, per prometheus-operator convention.

## Assumptions and known gaps (see also each file's own header comments)

- Container images (`ghcr.io/OWNER/thesis-*`) are placeholders — this
  thesis's own components have no build pipeline or registry yet (out of
  this package's scope). Marked `TODO(VERIFY)` at each site.
- `versions.env`'s `RABBITMQ_TOPOLOGY_OPERATOR_VERSION`, `SCYLLADB_OPERATOR_VERSION`
  and `K3D_VERSION` were `TODO_VERIFY_IN_P1` placeholders; resolved
  03/09/2026 against each project's GitHub Releases API (see
  `docs/implementation.md` and `versions.env` for the pinned numbers and
  provenance). `RABBITMQ_CLUSTER_OPERATOR_VERSION` was added at the same
  time — the original placeholder set named only the Topology Operator,
  but the broker itself needs the Cluster Operator pinned too.
- `ktwin_queue_depth` (referenced by `eac/monitor.py` and this dashboard)
  and a true "current replicas per mode" gauge are both **known gaps**,
  not silent assumptions — see `platform/grafana-dashboard-odte.json`'s
  panel-level comments for exactly what is and is not wired up yet.
- The microservice-mode RabbitMQ queue naming convention
  (`<interface>-queue`, vhost `/`) is this thesis's OWN convention, chosen
  to match `eac/knowledge.py`'s own field defaults — it is not a verified
  upstream KTWIN naming scheme (upstream's Trigger-owned queues are
  internally named by `eventing-rabbitmq`).
- The drain-strategy choice inside the blue/green swap
  (`src/operator_patch/README.md` §3 step 5) is explicitly left open for a
  P1 measurement, not decided here.

## Secrets this layer expects (provision out of band; never commit them)

Nothing in this directory contains a credential, and no ConfigMap here ever
should. Two Secrets carry RabbitMQ credentials, in the two forms their
consumers need:

| Secret | Keys | Consumed by | Why that form |
|---|---|---|---|
| `rabbitmq-default-user` (created by the RabbitMQ Cluster Operator; nothing to provision) | `connection_string` | KEDA `TriggerAuthentication` in `render/microservice-scaledobject.yaml` (`secretTargetRef`) | KEDA's AMQP RabbitMQ scaler takes a connection URI. Fixed 04/09/2026 (operator patch 0003); it had named a Secret that did not exist |
| `rabbitmq-default-user` | `username`, `password` | the EAC Deployment, injected as `RABBITMQ_MANAGEMENT_USERNAME` / `RABBITMQ_MANAGEMENT_PASSWORD` | the RabbitMQ **management API authenticates with HTTP Basic**, so `src/eac/monitor.py`'s client needs a username/password pair. The ConfigMap only names the environment variables (`rabbitmq.username_env` / `password_env`), never the values |
| `ktwin-rabbitmq-management-conn-http` (provision out of band) | `host` | KEDA `TriggerAuthentication` in `render/drain-time-scaledobject.yaml` | the drain-time scaler reads queue rates over the management API, so it needs an HTTP-form URI, which `rabbitmq-default-user` does not carry |

**The EAC's references are not optional.** Until 04/10/2026 they named a
`ktwin-rabbitmq-management-conn` Secret that never existed, with
`optional: true`, so the pod started with empty credentials, logged
`rabbitmq_unauthenticated` once, and every queue query through campaign 1
returned HTTP 401: the controller had no load signal at all, and nothing
failed. A missing Secret now stops the pod at start-up, which is the
failure someone notices.

## Full pinned version list

See `platform/versions.env` for the authoritative, single-source list with
per-line provenance and dates. `src/tests/test_manifests.py` cross-checks
every pin against the version strings quoted in `docs/design.md` and
`docs/implementation.md`, so this README does not repeat the numbers (to
avoid a second place they could drift from).
