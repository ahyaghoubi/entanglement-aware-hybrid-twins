# Problem, research questions and hypotheses

> Part of the [thesis documentation](README.md). Prev: [Related work](related-work.md) · Next: [Design](design.md)

## Problem statement
Existing serverless Digital Twin platforms — KTWIN foremost among them — deliver elasticity and cost savings but suffer three coupled problems:

1. **Latency vs cost is managed blindly.** Everything is a scale-to-zero function, so cold starts (L2) and an un-scalable dispatcher tier (L1) cap responsiveness, while the platform has no principled way to decide *which* twins deserve always-on resources.
2. **The platform is entanglement-blind (L6).** It cannot tell whether a twin is faithfully tracking reality, so it cannot react when synchronisation degrades — exactly the proactive behaviour the proposal demands.
3. **The cloud-to-edge dimension is unexploited (L3).** Placement is static and single-cluster, so the platform cannot move latency-critical or poorly-entangled twins closer to their devices.

(L1–L6 are KTWIN's stated limitations — see [background.md](background.md#the-base-platform-ktwin).)

**Thesis problem:** *How can a serverless Digital Twin platform be extended so that it continuously measures cyber-physical entanglement and uses that measurement, together with load signals, to manage resources adaptively — preserving serverless cost/energy savings while meeting the timeliness and completeness needs of each twin across the cloud-to-edge continuum?*

## Research questions
- **RQ1 (Measurement).** Can ODTE be computed online, cheaply and accurately *inside* a Kubernetes-native serverless DT platform, per twin instance and interface?
- **RQ2 (Hybrid execution).** Does letting each twin type run as either a serverless function or a long-lived microservice — chosen by policy — improve the latency/cost trade-off versus KTWIN's all-serverless default?
- **RQ3 (Proactive scaling).** Does queue-depth/ODTE-driven (proactive) scaling of the dispatcher and service tiers remove KTWIN's ~350 req/s bottleneck and reduce cold-start impact versus reactive concurrency scaling?
- **RQ4 (Edge placement).** Does ODTE/latency-aware placement across a cloud-to-edge topology improve entanglement for latency-critical twins without disproportionate cost?
- **RQ5 (Sustainability).** What is the energy/resource cost of the added intelligence, and does the system still deliver net energy savings versus always-on provisioning?

## Hypotheses (from the proposal — operationalised)
The proposal commits to five hypotheses. Each is restated with a concrete, measurable success criterion; the experiments that test them are in [evaluation.md](evaluation.md) and the full mapping is in the [traceability matrix](evaluation.md#traceability-rq--hypothesis--mechanism--experiment--metric).

| # | Hypothesis (proposal) | Operational success criterion |
|---|-----------------------|-------------------------------|
| H1 | **Performance** — serverless improves scalability & cost while keeping acceptable performance for non-real-time industrial apps | At equal injected load: throughput ≥ KTWIN-vanilla; end-to-end p95 latency within a **pre-registered margin** of the over-provisioned baseline (set at M1 before result-gathering); total resource use (pod-seconds) no worse than KTWIN-vanilla *after the separately-reported controller overhead is accounted for* |
| H2 | **Adaptability** — dynamic adaptation to changing workload across cloud-to-edge | System reconfigures (scale/mode — and, if implemented, placement) in response to injected load & network changes without manual intervention; measured reaction time and ODTE recovery time. **Core claim rests on scale + mode switching; placement is a contingent extension** |
| H3 | **Deployment efficiency** — serverless reduces deployment time & simplifies lifecycle | `auto` mode removes manual per-twin scaling/mode decisions (operator declares intent; platform realises it). Measured by time-to-deploy a new twin type, cold-to-serving time per mode, and the number of manual tuning actions eliminated — *honestly acknowledging the one added CRD field* |
| H4 | **Cyber-physical entanglement (ODTE)** — serverless + real-time processing improves ODTE | ODTE measured continuously; entanglement-aware policy keeps ODTE above its per-twin target (set from nominal update periods, *not* tuned to flatter the system) under degradation where baselines drop |
| H5 | **Sustainability** — scaling & idle reduction improve energy efficiency | **Primary:** CPU-seconds per processed event lower than the always-on baseline. **Secondary (best-effort):** Joules via RAPL/Kepler with measurement caveats. Controller overhead quantified separately |
