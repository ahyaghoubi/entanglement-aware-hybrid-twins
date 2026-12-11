# Software design

How the code is built and why. This is the **software** design; the *research*
design — the directions considered, the hypotheses, the ODTE model — is
[`docs/design.md`](../docs/design.md). Where the two touch, this document defers
to that one and to the [ADRs](../docs/decisions/).

Most of the software is tested offline, and the collector, forecaster, EAC,
CRD layer and execution-mode operator change were also run on a development
Kubernetes cluster and in the measurement campaigns; see
`docs/implementation.md` for the component-by-component boundary.

## Three invariants

Everything else follows from these. Breaking one is a design change, not a
refactor.

**1. Intent and mechanism are separate.** The EAC decides *what should be true*
and writes it down: three Kubernetes merge patches — `spec.executionMode`,
`spec.placementPolicy.tier`, and replica bounds on a KEDA `ScaledObject`. The
operator makes it true, because a Knative `Service` and a `Deployment` are
distinct objects and switching between them is a blue/green swap behind
RabbitMQ, not an in-place mutation ([ADR-0004](../docs/decisions/ADR-0004-controller-and-hybrid-switching.md)).
The consequence that surprises people: the controller needs no controller-runtime,
no informers and no CRD types of its own — an HTTP client and a token suffice,
which is what makes it Python ([ADR-0013](../docs/decisions/ADR-0013-implementation-language-split.md)).

**2. The measurement path never touches the event store.** The ODTE Collector is
a Knative Trigger sink: CloudEvents arrive over HTTP and `T`, `R` and `A` are
computed from event metadata in memory. If it queried the store, store latency
would sit inside Eq. (2)'s observation term and every ODTE number would be
entangled with a component that is not under test
([ADR-0009](../docs/decisions/ADR-0009-event-store-and-collector-path.md)).

**3. The contract between the two languages is data, not types.** Go (the
operator fork) and Python (everything else) share no code. They share the CRD
schema, the golden rendered manifests in `manifests/render/`, the Prometheus
metric and label names, and the component config schemas. `tests/test_manifests.py`
asserts that the manifests, the docs and the code still agree — that test is the
drift alarm, and it runs offline.

## Component map

```
ktwin_common/     the shared contract. CloudEvents 1.0 HTTP binding (binary and
                  structured), Prometheus text exposition, a routed HTTP server,
                  a JSON client with an injectable transport, RFC 3339 and
                  duration parsing, injectable clocks. Every other package
                  depends on this and on nothing else.

odte_collector/   config -> observation -> windows -> metrics -> aggregate,
                  wired by server.py. Implements ADR-0005 Eqs. (1)-(6) for
                  PT->DT and (7)-(11) for DT->PT. validation.py is the RQ1
                  accuracy harness: it generates a trace with known T and R and
                  checks the collector recovers them.

eac/              MAPE-K, one module per letter: knowledge (targets, twin graph,
                  action history, commanded state), monitor (Prometheus,
                  RabbitMQ, forecaster adapters), analyse (snapshot + knowledge
                  -> assessments), plan (pure rule policy -> actions), execute
                  (Kubernetes or dry-run), loop (one reconcile pass, plus the
                  controller's own metrics).

forecaster/       models (seasonal-naive, Holt-Winters, moving-average, each
                  with prediction intervals), burst_guard (the deviation-from-
                  forecast rule), backtest (walk-forward, no leakage), server
                  (a KEDA metrics-api endpoint plus a richer /forecast).

twin_services/    echo_service reports t_exec via a CloudEvent extension so the
                  collector can include it per Eq. (2); anomaly_service is the
                  optional D4 showcase — two statistical detectors, explicitly
                  not ML.

manifests/        crd/ (the schema extension), render/ (the operator's
                  conformance specification), platform/ (cluster, pins,
                  recording rules, dashboard), eac/ and collector/ (deployment
                  and least-privilege RBAC).

operator_patch/   the Go change specification for the forked ktwin-operator.
                  Compiled and tested in the upstream fork worktree; the fork
                  itself is not vendored in this repository.
```

`experiments/` is a second source root: `harness/` (matrix expansion, command
runner, preflight, energy, fidelity, collection, campaign driver) and
`analysis/` (statistics, adaptive repetition, changepoint, reporting), with
`matrix/` and `scenarios/` holding the experiment design as validated JSON.

## The data contracts, precisely

- **Metrics.** `ktwin_observation_seconds` (histogram; labels `twin_interface`,
  `twin_instance`, `direction`) whose bucket list always contains each
  interface's `T_d` as an explicit boundary, so
  `increase(bucket{le=T_d}) / increase(count)` is Eq. (4) computed exactly in
  PromQL. Gauges `ktwin_timeliness`, `ktwin_reliability`, `ktwin_availability`,
  `ktwin_odte` carry the same labels. The controller adds `eac_*` series
  (reconciles, actions by kind, reconcile duration, stale metrics, burst guard,
  queue depth, commanded mode, target replicas).
- **CRD.** `executionMode` (`serverless` | `microservice` | `auto`),
  `odteTargets` (`odteTarget`, `desiredTimelinessSeconds`), `placementPolicy`
  (`tier`, `latencyCritical`), plus status fields the operator reports.
- **Golden manifests.** `manifests/render/` is what the operator must produce,
  modulo name and namespace substitution. Write the conformance test before the
  rendering code.
- **Run records.** `analysis/io.py` defines the schema the harness emits and the
  analysis consumes; `tests/test_harness.py` asserts a dry-run campaign produces
  records the real loader accepts. That cross-package test is the one that
  catches integration drift.

## Two control flows worth knowing

**One event through the collector.** HTTP POST → CloudEvent decoded (binary or
structured) → required attributes checked (`time`, `subject`, the interface
extension) → **interface must be configured**, else 400 and counted → instance
cap checked, else 429 and counted ([ADR-0014](../docs/decisions/ADR-0014-testbed-trust-boundary.md))
→ observation computed per Eq. (2), negatives clamped and counted as a clock-skew
signal → recorded in the sliding window and observed into the histogram → 204.
Gauges are recomputed at scrape time, after pruning.

**One reconcile pass.** Monitor collects a snapshot (ODTE from Prometheus, queue
depth from RabbitMQ, optionally a forecast) → analyse turns snapshot plus
knowledge into per-interface assessments, including the burst-guard condition and
staleness → plan emits an ordered list of actions, with safety invariants applied
last and unconditionally → execute applies or records them → knowledge records
what happened, which is what makes cool-downs and dwell times work.

## Testing strategy

- **The policy core is pure.** No I/O, no wall clock; clocks and transports are
  injected. Every rule — hysteresis, cool-down, asymmetric revert dwell, burst
  guard, safety floors, stale-metrics hold — is a unit test rather than a cluster
  experiment.
- **Known-answer tests over self-consistency.** The statistics are checked
  against hand-computed examples and, where available, cross-checked against
  SciPy. One test asserts the fact the evaluation plan rests on: at n=3 the
  smallest achievable two-sided Mann-Whitney p is 0.10, so significance is
  mathematically impossible there.
- **The RQ1 harness proves the metric, not the mechanism.** It feeds a trace with
  known `T` and `R` through the real collector code path and compares.
- **Consistency tests bind the layers.** Manifest pins are compared against the
  versions quoted in the docs; every metric referenced in a recording rule or
  dashboard must exist in the source; ConfigMaps are loaded through the real
  loaders; the RBAC is compared against the calls `execute.py` actually makes.
- **Warnings are errors** (`pyproject.toml`), which is why tests close HTTP error
  responses rather than leaving sockets for the garbage collector.

## Extending it

- **A new policy rule** goes in `eac/plan.py` as a pure function with a
  human-readable `reason`, plus tests for the rule firing *and* for it not firing
  inside the hysteresis band. Defaults live in `PolicyConfig`, never inline.
- **A new metric** must be added to the code, the recording rules or dashboard if
  it belongs there, and will then be checked by `tests/test_manifests.py`. A
  dangling reference fails the suite.
- **A new baseline system** goes in `experiments/matrix/systems.json` with the
  flags and manifests that select it, and `contingent: true` if the docs mark it
  optional.
- **A new component** takes `ktwin_common` and nothing else, exposes `/healthz`
  and `/metrics`, takes an injectable clock and transport, and never grows a
  third-party dependency.

## Deliberately absent

Named so nobody "fixes" them by accident:

- **controller-runtime, informers, leader election, HA.** The EAC polls, runs
  single-replica, and exports its own reconcile duration so the cost of that
  choice is measured rather than argued ([ADR-0013](../docs/decisions/ADR-0013-implementation-language-split.md)).
- **Authentication on the collector sink and the forecaster's observation
  endpoint**, a request-body cap and a socket read timeout. Accepted for a
  single-machine testbed, with consequences stated for the evaluation chapter
  ([ADR-0014](../docs/decisions/ADR-0014-testbed-trust-boundary.md)). The body-cap
  numbers are deliberately deferred until M1 supplies real event sizes.
- **Retrospective ODTE recomputation.** Following from invariant 2: the metric is
  computed live from the stream, so there is no history to recompute over unless
  the raw event stream is captured per run.
- **A learned or reinforcement-learning policy.** No training data exists before
  the campaign runs ([ADR-0011](../docs/decisions/ADR-0011-rule-based-core-predictive-extension.md)).
- **An `operator/` directory and an `sdk-ext/` directory.** The operator stays an
  upstream fork specified by conformance manifests rather than a vendored copy;
  nothing has yet needed an SDK addition, and an empty promise is worse than an
  absence.
