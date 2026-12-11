# Design

> Part of the [thesis documentation](README.md). Prev: [Problem & questions](problem.md) · Next: [Methodology](methodology.md). Architecture diagram: [diagrams/architecture.svg](diagrams/architecture.svg). Locked design decisions: [decisions/](decisions/).

## 1. Candidate innovation directions (all documented)

Every credible direction is documented so the choice is on the record. **D1 is the recommended primary contribution; D2 is its built-in mechanism. D3–D5 are optional extensions or fallback scopes.**

### D1 — Entanglement-aware, hybrid (microservice + serverless) adaptive management ★ RECOMMENDED
**Idea.** Add ODTE as a measured, first-class signal and a control loop that (a) selects each twin type's execution mode (always-on microservice vs scale-to-zero function) and (b) tunes scaling/placement to keep ODTE above per-twin targets at minimum cost/energy.
**Addresses.** L6 (entanglement-blindness), L1/L2 (bottleneck & cold start, via mode choice), and the proposal's adaptability + entanglement themes.
**Novelty.** Worded precisely (see the [novelty defence](related-work.md#novelty-defence-updated-03072026)): entanglement-aware orchestration itself is *not* new — the TIoT 2024 middleware exposes ODTE to a Kubernetes-enforcing orchestrator, and the MIC 2024 TMP proof-of-concept already performs reactive entanglement-triggered migration and vertical scaling. What no published system does is couple the signal **proactively** (queue depth + forecasting) to **serverless** mechanisms — scale-to-zero, cold-start management and runtime serverless↔microservice mode switching — inside an open DT platform, with cost/energy in scope. That coupling is D1's claim.
**Feasibility (single machine).** High — the controller is lightweight; experiments run at 1–5 neighbourhood scale.
**Proposal alignment.** Highest — hits H1, H2, H4 directly and H5 indirectly.
**Risk.** Medium — defining ODTE targets and policy needs care; mitigated by starting rule-based before anything learned.

### D2 — Proactive / predictive autoscaling of dispatchers and services ★ RECOMMENDED (mechanism within D1)
**Idea.** A **hybrid proactive + reactive** scaler: (i) **KEDA** RabbitMQ queue-depth scaling as the reactive backbone (scales dispatchers/services on backlog, 0→N) — attacks the ~350 req/s bottleneck; (ii) a light **forecasting** layer (Prophet or small LSTM, **archetype-aware** à la AAPA) feeding a KEDA external metric to pre-scale 5–15 min ahead; (iii) cold-start relief via **`min-scale≥1` warm paths** for hot/critical twins and **histogram-based pre-warming** (*Serverless in the Wild*). Per *TokenScale*, the forecast sits *on top of* the reactive trigger (the safety net).
**Addresses.** L1 and L2 head-on.
**Novelty.** Medium-high in the DT context; predictive autoscaling is active research but not yet applied to a DT platform's dispatcher tier nor coupled to an entanglement (ODTE) signal.
**Feasibility.** High — KEDA, warm-pools, histogram pre-warming are single-node-friendly. *Skip* microVM snapshotting and heavy RL (cite as related/future work).
**Risk.** Low-medium — forecasting is weak under bursty load; the reactive KEDA floor de-risks it.

### D3 — Cloud-to-edge placement and live migration of twins
**Idea.** Model a cloud + edge topology (KubeEdge) and place/migrate Twin Services by latency, ODTE and cost (placement is NP-hard; use a heuristic/online algorithm in the spirit of Li et al. 2024).
**Feasibility (single machine).** Medium — edge must be *emulated* (KubeEdge nodes as containers, `tc netem` for link latency). Risk of plumbing eating the timeline.
**Decision.** Include a **scaled-back** version (2-tier emulated topology, ODTE/latency-aware placement decision) as part of D1's placement action, not a full migration optimiser, unless time allows.

### D4 — AI-native Twin Services (anomaly detection / predictive maintenance)
**Idea.** Reference Twin Services running lightweight ML (Isolation Forest / autoencoder; LSTM) over the ScyllaDB history, closing the monitor→predict→act loop (L4).
**Decision.** Optional showcase — one anomaly-detection service to illustrate D1 (ODTE degradation as a trigger), not a core contribution.

### D5 — Multi-protocol / MQTT 5 routing improvements
**Idea.** Fix KTWIN's MQTT/CloudEvents header-routing limitation using MQTT 5 user properties (L5).
**Decision.** Out of core scope; a possible side-improvement if it unblocks D2's throughput.

**Summary matrix**

| Dir | Novelty | Feasibility (1 machine) | Proposal fit | Role |
|-----|---------|------------------------|--------------|------|
| D1 | High | High | Highest | **Core** |
| D2 | Med-High | High | High | **Core mechanism** |
| D3 | High | Medium | High | Scaled-back extension |
| D4 | Med | High | Medium | Optional showcase |
| D5 | Low | High | Low | Out of scope |

## 2. Recommended approach — the thesis in depth

**One-line thesis:** *Extend KTWIN into an ODTE-aware, hybrid microservice+serverless Digital Twin platform whose control loop keeps each twin's entanglement above target at minimum cost and energy across a cloud-to-edge topology.*

### Conceptual contributions
1. An **in-platform ODTE measurement model** for serverless DTs from event metadata, exposed as Prometheus metrics.
2. A **hybrid execution model**: each Twin Interface realised as a Knative serverless function *or* a long-lived microservice (Deployment), with a declarative policy and safe switch-over.
3. An **entanglement-aware adaptive controller (EAC)** consuming ODTE + queue depth + (optional) forecast, emitting scaling, mode-switch and placement actions.
4. A **cloud-to-edge placement action** (emulated) relocating latency-critical/low-ODTE twins toward the edge tier.
5. An **evaluation methodology** tying the above to the five hypotheses, reproducible on commodity hardware.

### System architecture
See [diagrams/architecture.svg](diagrams/architecture.svg) for the full picture (new components in orange). In words: KTWIN's control plane (Operator + Twin Graph/Redis) gains new CRD fields (`executionMode`, `odteTargets`, `placementPolicy`); the application plane (RabbitMQ broker, Dispatchers, Twin Services, ScyllaDB event store) gains an **ODTE Collector** (emits entanglement metrics to Prometheus), **KEDA** (queue-depth scaling), and the **Entanglement-Aware Controller (EAC)** which reads ODTE + queue depth + forecast and writes scaling/mode/placement actions.

### The ODTE metric, made concrete
The published ODTE metric (Bellavista et al., *IEEE OJCOMS* 2024) is deliberately modelled on manufacturing **OEE**: a **product of factors in [0,1]**, where any weak factor drags the whole score down (the "weakest-link" property). The exact closed forms are now transcribed from the version-of-record PDF in **[ADR-0005](decisions/ADR-0005-odte-formula-resolved.md)** (superseding the open question in [ADR-0001](decisions/ADR-0001-odte-formula.md)); the operational summary:

> **ODTE = Timeliness (T) × Reliability (R) × Availability (A)** per **direction** — the paper's Eq. (12) defines overall ODTE as the *pair* ⟨ODTE_PT→DT, ODTE_DT→PT⟩, never a single cross-direction product.

- **Observation (Eq. 2):** per update, `o = t_received_by_DT − t_produced_by_PT + t_exec`, where `t_exec` is the time the DT takes to change state. **Cold-start, queueing and processing delay are therefore inside the metric by definition** — the causal chain "pre-scaling / mode switching → smaller o → higher T → higher ODTE" comes from the published metric itself, which is exactly the lever H4 needs.
- **Timeliness (T, Eqs. 3–4):** *not* a normalised age ratio — an **empirical quantile-rank**: `T(T_d, t, O)` = the fraction of observations in window *t* at or under the per-twin **desired timeliness T_d** (the paper's example: T(200 ms, 5 m, O) = 0.999 ⇒ 99.9% of updates met the requirement). Each KTWIN event carries a timestamp, twin interface and instance id, so o and T are computable from event metadata.
- **Reliability (R, Eq. 5):** received vs expected per-second update rate over the window, capped at 1 (expected rate known from the Twin Interface spec / scenario intervals).
- **Availability (A, Eqs. 6 & 10):** **A = 1 by definition for PT→DT** (no digital actions to perform — device drop-out shows up in R); for DT→PT, A is **heartbeat-based** up-time. On the monitoring-dominated Smart City workload, **ODTE_PT→DT is the primary controlled variable**; DT→PT is computed only if the optional actuating showcase (D4) is built.
- **Per-twin targets:** each Twin Interface declares an `odteTargets` value and threshold T_d. The intended rule is to derive targets from a verified nominal update schedule; the current Smart City publishers have variable cadences, so the prototype's numeric thresholds remain author-set until the workload schedule and derivation are fixed before comparative runs ([workload audit](workload-audit.md)). Declaring the threshold in the twin description follows the TMP blueprint precedent (MIC 2024). Target selection remains a construct-validity threat (see [evaluation.md](evaluation.md#threats-to-validity)).
- **Aggregation:** instance → interface → system, via the twin-graph relationships cached in Redis (reported alongside, never replacing, the per-direction values).
- **Where computed:** a lightweight **ODTE Collector** — a **Knative Trigger sink** receiving CloudEvents from the broker — exports `ktwin_odte`, `ktwin_timeliness`, `ktwin_reliability`, `ktwin_availability` as Prometheus metrics labelled by `twin_interface`/`twin_instance`/`direction`. It deliberately does **not** read the event store ([ADR-0009](decisions/ADR-0009-event-store-and-collector-path.md)): if the metric path queried the database, store latency would land inside Eq. (2)'s observation term and every ODTE number would be entangled with a component that is not under test. Implemented in [`src/odte_collector/`](../src/odte_collector/), with an RQ1 accuracy harness (`make odte-validate`) that checks the computed T, R and ODTE against a synthetic trace of known ground truth. Implementation trick (from ADR-0005): keep a **histogram of o with an explicit bucket boundary at T_d** — then T is `increase(bucket{le=T_d})/increase(count)`, i.e. Eq. (4) computed exactly in PromQL. The (archived) `fglmtt/2023-tiot-artifacts` reference implementation uses the same histogram-plus-threshold machinery, confirming the reading.

### The Entanglement-Aware Controller (EAC)
- **Form:** a small Kubernetes controller running a periodic reconcile. Implemented in Python, standard library only, because it only ever *expresses intent* — four merge patches since [ADR-0034](decisions/ADR-0034-warm-floor-and-when-to-switch.md) — and therefore needs no controller-runtime; the operator fork stays Go, since that is where objects are rendered ([ADR-0013](decisions/ADR-0013-implementation-language-split.md)). The policy core is pure and deterministic, so every rule below is a unit test in [`src/eac/`](../src/eac/) rather than a cluster experiment.
- **Inputs:** ODTE per interface, RabbitMQ queue depth (KEDA/Prometheus), optional load forecast.
- **Policy (start simple → escalate):** (1) **rule/threshold baseline** — if ODTE < target or queue rising → scale out / pre-warm / switch hot twins to microservice mode; if load low and ODTE comfortable → scale to zero / revert to serverless to save energy; (2) **predictive layer** — feed a short-horizon forecast to act before bursts, **with a burst guard**: whenever observed arrivals leave the forecast's confidence band, forecast-driven pre-scaling is suspended in favour of the reactive queue-depth floor (the deviation-from-forecast principle of BASE, arXiv:2402.12962; AAPA's reported 2–8× resource overspend under spike-dominated load is the cautionary tale for trusting a predictor through bursts); (3) **(stretch) learned policy** — only if time permits and it beats the rule baseline meaningfully.
- **Actions:** create/patch **KEDA ScaledObjects**; flip `executionMode` (Knative ⇄ Deployment); set node-affinity labels for cloud vs edge placement.
- **Safety:** hysteresis/cool-down to avoid flapping; never below per-twin minimum replicas for latency-critical twins.

### Hybrid execution model
Add `executionMode: serverless | microservice | auto` to the Twin Interface CRD. `serverless` = Knative Service (scale-to-zero); `microservice` = plain Deployment + Service (always-on, no cold start); `auto` = the EAC decides. The Operator renders the right objects and migrates safely (drain, dual-run, cut over). This directly tests the proposal's serverless-vs-microservice trade-off and Bellavista's order-of-magnitude latency finding.

### The EAC as a MAPE-K loop
The EAC is, in autonomic-computing terms, a **MAPE-K** loop (Monitor–Analyse–Plan–Execute over shared Knowledge; Kephart & Chess 2003): *Monitor* = ODTE + queue depth from Prometheus; *Analyse* = compare to per-twin targets / forecast; *Plan* = choose scale / mode / placement actions; *Execute* = patch KEDA ScaledObjects, flip `executionMode`, set node affinity; *Knowledge* = the twin graph (Redis) + targets. Framing it this way lets the evaluation borrow self-adaptive-systems vocabulary (setpoint, stability, settling time) and the autoscaling taxonomy (reactive vs proactive; threshold / control-theory / forecasting / RL — Lorido-Botran 2014; Ullah 2018).

### Feasibility notes (validated against Knative/KEDA docs; refreshed 03/07/2026)
These shaped the design and de-risk it:
- **Mode switch is a swap, not an in-place mutation.** A Knative `Service` and a plain `Deployment` are distinct objects; the EAC realises a switch by standing up one and draining/removing the other **behind RabbitMQ as a durable buffer** (KTWIN already uses it), so in-flight events survive and no requests drop. This blue/green-style swap avoids the route-reprogramming and cold-start pitfalls of trying to mutate a single object.
- **Prior-art status of the mode switch (searched 03/07/2026):** no published system was found that switches an individual workload between serverless (scale-to-zero) and long-lived microservice execution **at runtime**. The nearest lines of work are static traffic-splitting hybrids across VM+FaaS substrates (LIBRA, arXiv:2104.05491; Spock 2019; MArk 2019) and deployment-unit re-composition via function fusion (Fusionize; Konflux, arXiv:2601.11156; Provuse, arXiv:2603.06170) — neither changes a workload's execution model in place. The swap is therefore claimable as a novel mechanism; re-run this search at write-up (see [related-work.md](related-work.md#novelty-defence-updated-03072026)).
- **KEDA RabbitMQ queue-depth scaling (incl. scale-to-zero) is mature.** KEDA *owns the HPA it creates* — never attach a second HPA to the same target. As of **KEDA 2.20** the RabbitMQ scaler offers **five trigger modes** — `QueueLength`, `MessageRate`, `DeliverGetRate`, `PublishedToDeliveredRatio` and **`ExpectedQueueConsumptionTime`** (estimated queue-drain time; needs the HTTP management endpoint and `pollingInterval: 1`, or a `scalingModifiers` formula). Consequence: **the reactive baseline the predictive layer must beat is drain-time scaling, not bare queue length** — otherwise the comparison is a strawman (see [evaluation.md](evaluation.md#baselines)).
- **Putting KEDA behind a Knative Service is possible via `knative-extensions/autoscaler-keda`** (a drop-in replacement for `autoscaler-hpa`, managing hpa-class services only). Latest v1.22.1 (02/06/2026) and the README still says **alpha**, so the **fallback** is the cleaner story anyway: *the autoscaler choice is part of the mode* — serverless mode = Knative KPA (request/concurrency, scale-to-zero); microservice/worker mode = plain Deployment + **KEDA** (queue-depth). See [ADR-0004](decisions/ADR-0004-controller-and-hybrid-switching.md). Version pins as of 03/07/2026: KEDA v2.20.1, Knative Serving v1.22.1 (which also adds `kn.revision.request.queued`/`.active` metrics — useful EAC observables).

### Out of scope
Real multi-site edge hardware; production multi-tenancy/security hardening; a brand-new DT modelling language (we reuse extended DTDL); heavyweight ML training; in-place object mutation for mode switching. Named as future work / explicitly avoided.
