# Evaluation plan

> Part of the [thesis documentation](README.md). Prev: [Implementation](implementation.md) · Next: [Timeline](timeline.md). Artefacts will live in [`../experiments/`](../experiments/).

## Testbed (single machine)
- **Cluster:** `k3d` or `kind` (multi-node-in-Docker) on one workstation; one node group labelled `tier=cloud`, another `tier=edge`.
- **Edge emulation:** labelled nodes + `tc netem` (primary, per [ADR-0003](decisions/ADR-0003-edge-emulation.md)); **KubeEdge** optional realism upgrade only — note KubeEdge-inside-kind/k3d is undocumented territory. Topology deliberately small (≤ 6 emulated nodes), an order of magnitude below where published netem scalability limits bite; netem settings calibrated before each campaign.
- **Stack:** Knative Serving + Eventing, RabbitMQ (Knative Broker + Topology Operator), **KEDA**, ScyllaDB (or single-node/Cassandra fallback if RAM-limited), Redis, Prometheus + Grafana.
- **Energy measurement (updated 03/07/2026 — Kepler changed underneath us):** anchor to distinct ground truths for distinct things — **wall-plug meter = whole-node truth; RAPL = CPU-domain truth; IPMI = load-shape reference only** (they measure different quantities; the Kepler team itself expects Kepler-vs-IPMI to differ by tens of per cent). Attribute to workloads by a **CPU-time-proportional split** from cgroup accounting, labelled as an estimate. **Kepler was re-architected in 2025** (v0.10+; eBPF removed; now reads `/proc`/`/sys` + RAPL and does a CPU-time-proportional, *active-only* split — idle power is no longer attributed): it therefore implements *the same estimator* as our primary attribution, so agreement with Kepler validates **plumbing, not method** — model-level validation is against the wall-plug meter under A/B load. The KubeWatt criticism of unreliable per-container attribution (arXiv:2504.10702) targeted **pre-rewrite** Kepler; no independent assessment of the rewritten estimator is published yet — say so rather than citing the criticism against current Kepler. **FaasMeter is a modified OpenWhisk control plane, not a probe** — cite its Kalman/Shapley disaggregation method, do not claim it as a runnable cross-check on Knative. Practicalities: RAPL via powercap is **root-only since Linux 5.10** (CVE-2020-8694/PLATYPUS) — read energy on the host as root, never bind-mount powercap into node containers; on **AMD, RAPL exposes package+core only (no DRAM domain)** — record CPU vendor, kernel, governor, turbo state. Record an **idle baseline before each block**; report total J/run, active-attributed J/workload and CPU-seconds/event with the idle/active split explicit. Run Prometheus/Grafana **off the measured node**. Report energy **comparatively** (A/B on identical hardware, interleaved run order), never as absolute per-event Joules.
- **Hardware note:** the full stack is RAM-hungry — target ≥ 32 GB RAM / 8 cores; if constrained, use the *minimal profile* (single-node Scylla, reduced Knative, 1-neighbourhood). **The campaign machine must be Linux on x86-64, with root** ([ADR-0015](decisions/ADR-0015-where-the-campaign-runs.md)): the machine-state controls below — governor, turbo, host cpusets, RAPL, thermal counters — have no equivalent on macOS/Apple Silicon, so a laptop there is a development machine only, and nothing measured on it may be reported.

## Workload & use case
The core campaign uses a **thesis-authored 24-instance slice** of KTWIN's Smart City sample in one neighbourhood. It retains six Twin Interface types but repairs relationships in the sample graph. Only three types have direct physical PT→DT publishers: parking spot, streetlight and device. A fixed thesis-controlled schedule, its T_d derivation, and the 65-second delivery pilot are documented in [ADR-0020](decisions/ADR-0020-one-neighbourhood-smart-city-campaign.md) and [the workload audit](workload-audit.md). The active load shapes are a 5–40 Hz ramp, a 5→40 Hz burst and a 20% streetlight publisher dropout. Five-neighbourhood scale, the diurnal trace and cloud-edge link impairment are contingent. Device dropout is carried by the persistent MQTT publisher, which reports the actual onset and recovery; link impairment uses calibrated `tc netem` on the link.

## Load generation & benchmarking tooling
Drive two paths and report **elasticity/SLO** metrics (not just mean latency), following established FaaS-benchmarking practice (SeBS, ServiBench, Kuhlenkamp's elasticity methodology):
- **HTTP/event path:** **k6 arrival-rate executors** (open model — the official docs identify closed models with coordinated omission) as primary; a run is valid only if `dropped_iterations = 0` and the achieved rate is within 1% of target, both reported. **wrk2** (HdrHistogram, intended-start latency recording) runs once per key scenario as an independent coordinated-omission cross-check — runs ≥ 60 s (its 10 s calibration; ±1 ms sleep granularity), and it is unmaintained, so cross-check only.
- **Queue path:** publish to RabbitMQ with the persistent, **open-loop** QoS 1 Smart City publisher ([ADR-0022](decisions/ADR-0022-open-loop-mqtt-publisher.md): messages go out on schedule and PUBACKs are matched as they arrive, so a slow acknowledgement cannot delay the offered load) at declared per-instance cadence plus scenario-rate parking-spot traffic and let **KEDA** scale consumers — exercises queue-depth scaling that HTTP generators can't. Report achieved vs intended publish rate to expose generator saturation; end-to-end publish→delivery latency comes from shared-clock timestamps (see threats — a single-machine *strength*).

For a mixed HTTP/MQTT scenario, the declared profile applies **to each path**:
the 900-second burst offers 8,700 HTTP events and 8,700 MQTT publishes
(17,400 combined). The whole-run intended rate for each path is 9.667 Hz:
780 seconds at 5 Hz plus four 30-second windows at 40 Hz. The harness gates
the HTTP and MQTT achieved rates separately within 1% and requires both
drop/failure counters. A missing publisher summary invalidates the run.
- **Realistic shape:** replay **per-request/per-second traces** — the **Azure Functions 2021 invocation trace** (per-request arrivals; SOSP'21) and the **Huawei per-second traces** (SoCC'23 + EuroSys'25 cold-start release, `github.com/sir-lab/data-release`). The widely used **Azure 2019 trace is per-minute — never interpolate it to sub-minute bursts** (any sub-minute burstiness would be invented by the interpolator; use it only for slow diurnal shape). Scale traces to testbed capacity following **FaaSRail** (HPDC'24) rather than ad-hoc rate division. KTWIN's own Smart City event intervals remain the domain workload.
- Reference suites to borrow design from: **SeBS**, **vSwarm/vHive** (runs locally via docker-compose), **FunctionBench**, **ServiBench** (trace-based).

## Baselines
1. **KTWIN-vanilla** (all-serverless, reactive Knative concurrency) — the primary reference.
2. **All-microservice KTWIN** (every twin a long-lived Deployment) — the *low-latency, high-idle-cost* extreme.
3. **Over-** and **under-provisioned** fixed-pod KTWIN (as in the KTWIN paper) — anchors.
4. **OpenTwins-style microservice DT** (optional external baseline) — an independent, non-KTWIN system to sanity-check against, if time allows.
5. **Reactive-strongest:** KEDA RabbitMQ **`ExpectedQueueConsumptionTime`** (queue-drain-time, KEDA ≥ 2.20) on the dispatcher tier — the predictive layer must beat KEDA's strongest built-in policy, not a bare queue-length strawman.
6. **Published-forecasting reference (if time allows):** a Prophet+LSTM pod-count predictor re-implemented from the *Frontiers in Computer Science* 2025 recipe (DOI 10.3389/fcomp.2025.1509165) — anchors "Ours-predictive" against a peer-reviewed external design rather than only our own variants.
7. **Ours-rule** (EAC, threshold policy) and **Ours-predictive** (EAC + forecast + burst guard on top of the reactive KEDA floor).

## Metrics → hypotheses
- **H1 Performance:** throughput (events/s), end-to-end & per-tier latency (p50/p90/p95/p99), CPU/memory requested vs used, cost proxy (pod-seconds — a proxy, not real cloud cost). Compare Ours vs baselines at equal load. The p95 latency reference and acceptable margin were **pre-registered on 12/09/2026** — **1.5× the over-provisioned baseline's p95, decided on the upper bound of the 95% bootstrap CI on the ratio of medians** ([ADR-0017](decisions/ADR-0017-h1-latency-margin.md)); the full plan, including the decision rule for every other hypothesis, is [pre-registration.md](pre-registration.md).
- **H2 Adaptability:** reaction time to load/network changes; ODTE recovery time after a degradation event; manual interventions (target: zero).
  *Reaction time* is measured as the interval from the run's **stimulus** — an injected degradation, or a burst scenario's own step up in arrival rate — to the first change in the number of twin-workload pods. The observable has to be arm-neutral, because the criterion's reference arm (`keda-reactive-strongest`) runs with no EAC at all and therefore emits none of the controller's own, far more precise, action counters. Resolution is the scrape interval. [ADR-0018](decisions/ADR-0018-degradation-injection-and-reaction-time.md) argues the choice and its three limits.
- **H3 Deployment efficiency:** time to deploy a new Twin Interface; cold-start→serving time per mode; manual tuning actions eliminated.
- **H4 ODTE:** continuous `ktwin_odte` per interface; fraction of time ODTE ≥ target under degradation, Ours vs baselines.
- **H5 Sustainability:** **primary** = CPU-seconds per processed event and idle-state consumption; **secondary/best-effort** = Joules via RAPL/Kepler (with caveats); **controller overhead** reported separately so net savings are honest.

## Method & rigour
Hardened 03/07/2026 against systems-benchmarking best practice (Hoefler & Belli SC'15; Maricq et al. OSDI'18; Papadopoulos et al. IEEE TSE 2021; the "benchmarking crimes" SoK, EuroS&P 2019; SIGPLAN empirical-evaluation checklist). A serverless-specific study (arXiv:2305.04309) found FaaS run-to-run variance up to ~340%, and with n=3 per group the smallest achievable two-sided Mann-Whitney p is 0.10 — **significance is mathematically impossible at n=3**, so the old "≥3 repetitions" rule is void.

- **Repetitions, adaptively:** start at 10 runs per scenario×system cell and continue until the bootstrap 95% CI half-width on the median is below a pre-declared fraction of the median (tail percentiles get their own CIs and typically need more runs — Maricq et al.); report the final count per cell. Never report a bare median — always with its nonparametric CI (Hoefler & Belli).
- **Statistics:** Mann-Whitney U with **Holm correction** within each hypothesis family, and **Vargha-Delaney Â12 effect size** (with bootstrap CI) for every comparison, reported regardless of significance (Arcuri & Briand 2014). Effect sizes and dispersion over point estimates.
- **Run-order randomisation & interleaving:** conditions randomised per repetition block and interleaved in time (A/B/B/A) so thermal drift, page-cache and background-OS effects load onto both arms equally (Mytkowicz et al. 2009; duet-style reasoning, Bulej et al. 2020).
- **Seeds:** one derived seed per A/B block is passed to both generators. It sets k6's subsecond start offset and the MQTT publisher's within-second phase and parking identity rotation, so paired arms see the same configured sequence while blocks vary. The declared rate profile and physical-device cadence stay fixed.
- **Steady state detected, not assumed:** changepoint analysis on per-run time series (Barrett et al., OOPSLA 2017); runs without a steady segment are reported, not silently discarded.
- **Machine-state controls:** CPU governor pinned to `performance`, turbo disabled, package temperature and cpufreq throttling counters logged per run; load generator pinned to dedicated physical cores via **host-level cpusets, disjoint from the k3d node containers** (mechanism: [ADR-0021](decisions/ADR-0021-cpuset-isolation-mechanism.md)) — Docker CPU limits are *not* an isolation mechanism (Docker-mediated isolation measured as most noise-susceptible — arXiv:2511.03533, UCC 2025); event-store page cache normalised by a documented pre-warm applied identically in all arms.
- **Fidelity monitors (Mininet-HiFi style):** every run records generator-vs-SUT CPU per cpuset, achieved vs intended arrival rate, `dropped_iterations`, **ingress** queue-depth bounds (the system under test's own backlog is recorded as data, not a gate, and every run starts on drained queues: [ADR-0023](decisions/ADR-0023-queue-backlog-between-and-within-runs.md)), throttling/thermal events, **whether a degradation scenario's degradation actually happened** ([ADR-0018](decisions/ADR-0018-degradation-injection-and-reaction-time.md)) and the steady-state check; a run failing any monitor is repeated and the failure logged. A **null-service baseline** (pod-to-pod RTT/throughput vs host loopback) quantifies the k3d-in-Docker overhead once, since no peer-reviewed characterisation exists to cite.
- **netem calibration:** where link impairment is applied, injected delay/loss is verified against configured values (ping/iperf3) before each campaign; qdiscs shape egress only, so delays are applied on both directions (container-level tc emulation validated at moderate scale by Kollaps, EuroSys'20; large-scale netem limits — arXiv:2208.05862 — do not bite at our ≤6-node topology, but cite them).
- **Pre-submission audit:** evaluation chapter checked against the 22 benchmarking crimes and the SIGPLAN checklist; all configs versioned; document everything.

**Where this is implemented.** Each promise above is code, not intent:
[`experiments/analysis/`](../experiments/analysis/) holds the statistics
(exact and tie-corrected Mann-Whitney U, Holm correction per hypothesis family,
Vargha-Delaney Â12 with bootstrap CIs, the adaptive repetition rule, changepoint
steady-state detection — stdlib only, cross-checked against SciPy in tests);
[`experiments/harness/`](../experiments/harness/) holds the preflight
machine-state gate, the fidelity monitors, the energy attribution and the
seeded A/B/B/A campaign driver; [`experiments/matrix/`](../experiments/matrix/)
holds the design as validated data. The n=3 impossibility above has a named
regression test. The degradation injectors are code too, in
[`experiments/harness/inject.py`](../experiments/harness/inject.py), and a
degradation run whose degradation did not happen is invalid rather than
quietly ordinary. **No measurement exists**: dry-run numbers are synthetic and
labelled as such, and the live exercises this harness has had against a real
cluster were seam tests, never results
([ADR-0015](decisions/ADR-0015-where-the-campaign-runs.md)). See [reproduction.md](reproduction.md).

## Threats to validity
- *External:* simulation vs real edge hardware; scaled-down sizes (1–5 vs KTWIN's 20 neighbourhoods) — generalisation argued via KTWIN's own time-compression reasoning plus FaaSRail-style trace scaling, not claimed; netem fidelity self-validated by calibration (no positive published validation exists for small Docker topologies).
- *Internal:* single-machine contention between system-under-test and workload generator (mitigated by host-level cpuset pinning — Docker limits are not isolation); thermal drift and frequency scaling over long campaigns (mitigated by governor/turbo controls, logging and interleaved A/B/B/A ordering); k3d-in-Docker network overhead (quantified once via the null-service baseline and reported); energy-measurement noise on a shared host (isolated runs, idle baselines, CPU-seconds primary).
- *Construct:* ODTE targets are author-set; the current Smart City publisher does not establish the claimed per-interface nominal periods, so cadence and target derivation must be fixed before comparative runs ([workload audit](workload-audit.md)). Pod-seconds is a cost *proxy*; the forecaster is trained offline — guard against train/test leakage and tuning it to the same burst pattern it is evaluated on (held-out traces, two independent trace providers). **Trace-replay realism:** do not interpolate the per-minute Azure 2019 trace to sub-minute bursts; use per-request/per-second traces for burst shapes. ODTE Collector accuracy is validated against a synthetic trace with known T/R/A before comparative claims (RQ1).
- *Conclusion:* statistical power on one machine is fixable and fixed: adaptive repetition counts to CI convergence, Holm-corrected nonparametric tests, Â12 effect sizes with CIs — see [Method & rigour](#method--rigour).
- *A single-machine strength, claimed honestly:* all components share one kernel clock (Linux time namespaces are off by default and never virtualise `CLOCK_REALTIME`), so timestamp-difference metrics — Age-of-Information, one-way latency, ODTE's observation term — carry **no inter-node clock-offset error**, unlike distributed testbeds where one-way delay needs explicit clock synchronisation. (Argued from kernel documentation and the OWD-measurement literature; no prior AoI paper states it directly — flagged as our own reasoning.)

## Traceability (RQ → hypothesis → mechanism → experiment → metric)

| RQ | Hypothesis | Mechanism ([design.md](design.md)) | Experiment | Decision metric |
|----|-----------|-----------------------|------------------------|-----------------|
| RQ1 Measurement | H4 | ODTE Collector | Degradation runs vs baselines | `ktwin_odte` accuracy vs ground-truth trace; collector overhead |
| RQ2 Hybrid execution | H1, H3 | `executionMode` hybrid | Ours vs KTWIN-vanilla vs all-microservice | p95 latency, pod-seconds, cold-to-serving time |
| RQ3 Proactive scaling | H1, H2 | KEDA + forecast + warm paths | Load-burst & ramp scenarios | throughput ceiling (req/s), queue backlog, reaction time |
| RQ4 Edge placement | H2, H4 | ODTE/latency placement action | 2-tier emulated edge + `tc netem` | ODTE for latency-critical twins, migration count |
| RQ5 Sustainability | H5 | scale-to-zero vs warm trade-off | All scenarios, energy instrumented | CPU-seconds/event (primary), J/event (secondary), controller overhead |

**Contingency:** if the edge phase is cut, RQ4 and the *placement* facets of H2/H4 are dropped; H1, H2 (scale/mode), H3, H4 (measurement + scale/mode response) and H5 still stand on the core mechanisms.
