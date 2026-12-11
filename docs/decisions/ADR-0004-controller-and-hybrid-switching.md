# ADR-0004: EAC controller form & hybrid serverless↔microservice switching

Date: 19/06/2026 · Status: **proposed**

## Context
The thesis needs (a) a controller that turns ODTE + queue depth into actions, and (b) a way to run a twin type as either a scale-to-zero serverless function or an always-on microservice. Feasibility research (mid-2026, Knative/KEDA docs) established hard constraints:
- A Knative `Service` and a plain `Deployment` are **distinct objects** — you cannot mutate one into the other in place.
- **KEDA** RabbitMQ queue-depth scaling (incl. scale-to-zero) is mature and **owns the HPA it creates** (no second HPA on the same target).
- Knative KPA (concurrency, scale-to-zero) and HPA/KEDA are selectable **per service**. `knative-extensions/autoscaler-keda` can drive a Knative Service from KEDA but is **alpha** (v1.21.0, Jan 2026).

## Decision (proposed)
1. **Controller form:** implement the EAC as a Kubernetes controller (Go, Kubebuilder — reuse `ktwin-operator` scaffolding) running a periodic MAPE-K reconcile. Start with a **rule/threshold policy**; add a forecasting layer; treat a learned policy as stretch.
2. **Mode switch = blue/green swap behind a durable buffer.** To switch a twin type, stand up the target form (Knative Service ⇄ Deployment) and drain/remove the other, keeping **RabbitMQ as the buffer** so in-flight events are not lost. No in-place mutation.
3. **Autoscaler follows the mode (primary design):** serverless mode → Knative **KPA** (request/concurrency, scale-to-zero); microservice/worker mode → Deployment + **KEDA** (queue-depth). This needs no alpha components.
4. **Optional unification (secondary):** use `autoscaler-keda` to put KEDA behind a Knative Service — **only with a pinned version**, and never shipped without the (3) fallback working.

## Consequences
- The "autoscaler choice is part of the mode" design is clean and avoids alpha-dependency risk.
- Swap-based switching adds brief dual-running during cut-over — acceptable, and measurable as part of H3 (deployment efficiency) and H2 (reaction time).
- Buffering on RabbitMQ is already how KTWIN works, so this reuses existing machinery.
- If `autoscaler-keda` matures, the unified path becomes a nice-to-have, not a dependency.

## Addendum (03/07/2026) — versions refreshed, decision unchanged
- `autoscaler-keda` is now **v1.22.1 (02/06/2026)** and the README still says **alpha**; it manages hpa-class Knative services only. If used, pin it and match Serving 1.22.x.
- Pins as of this date: KEDA v2.20.1, Knative Serving v1.22.1 (adds `kn.revision.request.queued`/`.active` metrics — useful EAC observables).
- KEDA 2.20's RabbitMQ **`ExpectedQueueConsumptionTime`** (queue-drain-time) mode strengthens the reactive floor — it is both an EAC building block candidate and the strongest reactive baseline the predictive layer must beat ([evaluation.md](../evaluation.md#baselines)).
