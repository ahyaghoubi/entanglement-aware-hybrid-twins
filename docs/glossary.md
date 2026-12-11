# Glossary

> Part of the [thesis documentation](README.md). Prev: [Open questions](open-questions.md)

- **DT** — Digital Twin: a live virtual replica of a physical asset/process.
- **DTDL** — Digital Twin Definition Language: open standard for modelling twin types/relationships (Microsoft/OASC). KTWIN extends it with deployment settings.
- **ODTE** — Overall Digital Twin Entanglement: normalised [0,1] sync-quality metric = Timeliness × Reliability × Availability, defined **per direction** (PT→DT pair with DT→PT; A = 1 for PT→DT by definition). T is an **empirical quantile-rank**: the fraction of observations within the window at or under the desired timeliness T_d ([ADR-0005](decisions/ADR-0005-odte-formula-resolved.md)).
- **AoI** — Age of Information: time since the freshest received update was generated. ODTE's observation term is AoI-like but broader — it includes the DT's state-change execution time (queueing, cold start, processing).
- **T_d** — desired timeliness: per-twin threshold the timeliness quantile-rank is evaluated against; set from the twin's nominal update period.
- **Â12 (Vargha-Delaney)** — nonparametric effect size: probability a random observation from system A beats one from B (0.5 = no effect); reported for every comparison in [evaluation.md](evaluation.md#method--rigour).
- **Entanglement** — how faithfully and promptly a DT mirrors its physical counterpart (and vice-versa).
- **EAC** — Entanglement-Aware Controller: this thesis's control loop that turns ODTE + load into scaling/mode/placement actions.
- **FaaS / serverless** — Functions-as-a-Service; scale-to-zero, pay-per-use compute.
- **Cold start** — the latency to spin a function up from zero replicas (KTWIN: ~1–2 s).
- **KTWIN** — the base platform: a Kubernetes/Knative serverless DT platform.
- **Knative** — Kubernetes-based serverless framework; **KPA** is its autoscaler (concurrency-based, scale-to-zero).
- **KEDA** — Kubernetes Event-Driven Autoscaler; scales on external signals such as RabbitMQ queue depth.
- **KubeEdge** — CNCF edge-computing extension to Kubernetes; provides device twins / edge nodes.
- **CRD / Operator** — Custom Resource Definition / controller pattern used to extend Kubernetes (KTWIN's Twin Interface & Twin Instance).
- **CloudEvents** — open spec for event metadata; KTWIN routes on its headers.
- **OEE** — Overall Equipment Effectiveness (manufacturing); the Availability×Performance×Quality model ODTE is patterned on.
- **WLDT** — White Label Digital Twin: open-source Java DT library used in the ODTE papers' experiments. NB: WLDT core contains no ODTE code — the metric implementation lives in the archived `fglmtt/2023-tiot-artifacts` repo ([ADR-0005](decisions/ADR-0005-odte-formula-resolved.md)).
- **OpenTwins** — open-source Kubernetes microservice DT platform (Eclipse Ditto-based); the microservice baseline.
- **RAPL / Kepler / FaasMeter** — energy measurement: CPU energy interface / K8s power exporter / serverless energy profiler.
- **ADR** — Architecture Decision Record (see [decisions/](decisions/)).
- **p50/p95/p99** — latency percentiles. **pod-seconds** — a cost proxy (replicas × seconds running).
