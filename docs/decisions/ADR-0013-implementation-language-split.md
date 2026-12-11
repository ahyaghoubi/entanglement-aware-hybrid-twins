# ADR-0013: Python for the new components, Go only for the operator fork

Date: 02/09/2026 · Status: **accepted**

## Context
[implementation.md](../implementation.md#technology-stack) named **Go (Kubebuilder)** for the operator *and* the controller, on the sound reasoning that KTWIN is Go and its operator scaffolding can be reused. Building the components exposed a tension that the stack table did not anticipate:

- The **mode switch must be rendered by the operator** (ADR-0004: a Knative `Service` and a `Deployment` are distinct objects, so the switch is a blue/green swap of rendered objects). That work is unavoidably a Go change to a forked `ktwin-operator`.
- The **EAC does not need to render anything.** Per [ADR-0004](ADR-0004-controller-and-hybrid-switching.md) it *expresses intent* — it patches `spec.executionMode`, patches KEDA `ScaledObject` replica bounds and sets tier labels. Three merge patches against the API server. That needs an HTTP client and a token, not controller-runtime.
- The **ODTE Collector is a data-plane HTTP sink** (ADR-0009), and the **forecaster** is a small numerical service whose whole point is inspectable statistics.
- Nothing in the thesis's critical path is throughput-bound in the controller: the reconcile period is tens of seconds.

Against that, the decisive practical fact: a Python implementation of these three components could be **written and fully unit-tested immediately**, with deterministic clocks and injected transports, whereas Go code written without a toolchain to compile it is unverified text.

## Decision
1. **Go is retained for exactly one thing: the forked `ktwin-operator`** — the new CRD fields and the rendering/swap logic. Its conformance criterion is the golden manifests in `src/manifests/render/`, so the required behaviour is pinned by data before the Go is written.
2. **Python 3.10+, standard library only, for the new components:** ODTE Collector, EAC, forecaster, sample twin services, experiment harness and analysis pipeline. No third-party runtime dependencies at all.
3. **The policy core is pure.** No I/O, no wall clock, injected clocks and transports, so every rule is a unit test rather than a cluster experiment.
4. **The contract between the two languages is data, not types:** CRD schema, golden rendered manifests, Prometheus metric names and label sets, and the config schemas. A test asserts the manifests and the code agree, so drift is caught offline.
5. **The stack table in [implementation.md](../implementation.md) is corrected** to match this split, with this ADR as the reason.

## Consequences
- **Verified now, at a cost.** 225 offline tests exist for logic that would otherwise be unexercised until a cluster was up. The cost is two languages in one platform, and no compile-time sharing of types between operator and controller — mitigated by item 4.
- **No controller-runtime niceties** in the EAC: no informers, no work queues, no leader election out of the box. Consequence: the EAC is a periodic poller, single-replica, and that is stated. Leader election is unnecessary at one replica and is named as future work if the controller is ever run HA.
- **Performance is not a concern at this scale but must not be assumed away:** the controller's own reconcile duration and action counts are exported as metrics, and [evaluation.md](../evaluation.md#metrics--hypotheses) requires controller overhead to be reported separately, so the cost of this choice will be measured rather than argued.
- **The Python components are not "KTWIN code".** They are additive services deployed alongside it, which keeps the fork surface small — one operator patch — and makes the baselines easier to keep runnable, as [methodology.md](../methodology.md) requires.

## Reversal trigger
Reverse for a component that turns out to need in-cluster watch semantics (rather than polling) or per-event hot-path throughput the interpreter cannot sustain — the measurable symptoms being collector lag rising with load (ADR-0009's reversal trigger) or reconcile duration approaching the reconcile period. In that case the affected component is ported to Go against the same data contract; the contract is what makes such a port mechanical rather than a rewrite.
