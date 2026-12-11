# Reading list — papers to obtain

Priority: **★★★** must-read core · **★★** strongly relevant · **★** background. *(have)* = in the author's local library (not redistributed here, for copyright).

## ⬇ TO DOWNLOAD — sweep dated 03/07/2026 (citation-graph + mechanism + methodology round)
All IDs/DOIs below were fetched and verified on 03/07/2026 unless marked otherwise. Novelty verdict this round: gap holds under precise wording, and it still holds after reading the full text of every item tagged **(have)** below on 21/08/2026 — no new threat found. See [related-work.md](../related-work.md#novelty-defence-updated-03072026).

**Novelty-critical (read before any submission)**
- ~~★★★ Bicocchi, Fogli, Giannelli, Mingozzi, Picone, Virdis, **An Orchestration System for Digital Twin Trustworthiness in Industrial Environments**, *IEEE Trans. Industrial Informatics*, 2026 — DOI 10.1109/TII.2026.3692351.~~ **✓ obtained + read in full 21/08/2026** — held at `literature/core/Bicocchi_2026_Orchestration-DT-Trustworthiness_TII.pdf`. Red alert resolved: full-system TMP, mechanism is migration/placement + vertical reallocation (no serverless, no mode switching, no forecasting, no energy) — see [related-work.md novelty defence](../related-work.md#novelty-defence-updated-03072026).
- ★★★ Pereira, Almeida, Delicato, Batista, Cavalcante, Motta, **Enabling 6G digital twin ecosystems through middleware-based synchronization and management**, *Computer Communications* 255:108554, 2026 — DOI 10.1016/j.comcom.2026.108554. **(have, read in full 21/08/2026)** — held at `literature/core/Pereira_2026_MidDiTS-6G-DT-Middleware_CompCommun.pdf`. No threat: MidDiTS is a pure modelling/sync middleware (no Kubernetes, no serverless, no autoscaling); uses ODTE only as an evaluation metric on network-emulated 5G/6G QoS profiles. **This closes out the novelty-critical reading list — nothing left unread.**
- ★★★ Picone, Bouquillon, Pietri, Mamei, **Assessing the Impact of Cybersecurity Attacks on Digital Twin Metrics: An Experimental Study**, *IEEE CCNC 2026* — DOI 10.1109/CCNC65079.2026.11366535. **(have, read in full 21/08/2026)** First operational use of a *revised* ODTE — confirmed as a fourth distinct published ODTE-family formula ([ADR-0005 addendum](../decisions/ADR-0005-odte-formula-resolved.md)); detection, not resource actuation — cite and differentiate.
- ★★ Duran et al., **Toward Digital Twin-as-a-Service (DTaaS) Platforms: A Survey on Architecture, Design Requirements, and Performance Metrics**, *IEEE COMST*, 2026 — DOI 10.1109/COMST.2025.3635582. **(have, read in full 21/08/2026)** Names metric-driven DT orchestration as an open issue (verbatim quotes now in [related-work.md](../related-work.md#novelty-defence-updated-03072026) point 4); "serverless" appears only in its bibliography, never its own taxonomy.
- ★★★ Bicocchi, Fogli, Giannelli, Picone, Virdis, **Requirements and Design Architecture for Digital Twin End-to-End Trustworthiness**, *IEEE Internet Computing* 28(4):31–39, 2024 — DOI 10.1109/MIC.2024.3376439. **(have, CC-BY, read in full 03/07/2026)** — held at `literature/core/Bicocchi_2024_DT-End-to-End-Trustworthiness_MIC.pdf`. The TMP blueprint: its PoC already does entanglement-triggered migration + vertical scaling on Kubernetes, and declares per-DT entanglement thresholds — the TII 2026 paper's direct predecessor.

**Entanglement-adjacent DT work (position against)**
- ★★★ Fogli, Giannelli, Rossi, Stefanelli, **State Management Strategies for Stateful Digital Twin Migration in Industrial Scenarios**, *DCOSS-IoT 2025* — DOI 10.1109/DCOSS-IoT65416.2025.00075. **(have, read in full 21/08/2026)** Six state-handling techniques; "buffered replay" is the closest analogue to our RabbitMQ swap but solves a different problem — cite for vocabulary, must-cite for D3.
- ★★ Ding, Xu, Liu, **SLO-Aware Scheduling Deep Learning Inference for Digital Twin-Enabled Serverless Edge**, *IEEE IoT-J*, 2025 — DOI 10.1109/JIOT.2025.3565576. **(have, read in full 21/08/2026)** Confirmed single-server single-GPU CUDA-driver scheduling, not entanglement — differentiate explicitly.
- ★ Frasheri et al., **Towards multi-fidelity digital twins…**, *PerCom Workshops 2025* — DOI 10.1109/PerComWorkshops65533.2025.00053. **(have, read in full 21/08/2026)** Confirmed fidelity "modes" are internal-model-only, never execution substrate/placement — cite to disambiguate.
- ★ Zech et al., **Model-driven Digital Twins for AECO**, *MODELS-C 2025* — DOI 10.1109/MODELS-C68889.2025.00040. **(have, read in full 21/08/2026)** Uses ODTE purely for evaluation (T=0.997, R=1.0, A=1.0) — uptake evidence, not a fidelity paper.
- ★ Cakir et al., **Microservice-based Network Digital Twins: A Slicing Approach**, *IEEE GLOBECOM 2025* — DOI 10.1109/GLOBECOM59602.2025.11431765. **(have, read in full 21/08/2026)** Reactive+LSTM-forecast hybrid autoscaler per slice — QoS-driven, not entanglement/queue-driven; their "hybrid" ≠ our "hybrid".
- ★ Raza, Minerva, Crespi, Alvi, Herath, Dutta, **A comprehensive survey of Network Digital Twin architecture...**, *Computer Communications* 236:108144, 2025 — DOI 10.1016/j.comcom.2025.108144. **(have, read in full 21/08/2026)** Survey, not a system; independently cites the same Bologna-Modena/Ferrara lineage and states no ready NDT software exists for the edge-cloud continuum — corroborating evidence, not competing prior art.

**Autoscaling & hybrid-execution mechanisms**
- ★★★ Meng et al., **BASE: Burst-Adaptive Autoscaling via Stacked Ensembles**, *IEEE TSC* 19(2):963–976, 2026 (DOI 10.1109/TSC.2026.3668105; preprint arXiv:2402.12962 ✓). **(have)** Deviation-from-forecast burst detection — the EAC burst guard's design source; now peer-reviewed.
- ★★★ **Serverless Cold Starts and Where to Find Them** (Huawei), *EuroSys 2025* — DOI 10.1145/3689031.3696073; arXiv:2410.06145. **(have)** Production cold-start decomposition + public per-function data (`github.com/sir-lab/data-release`).
- ★★ **LIBRA: An Economical Hybrid Approach for Cloud Applications with Strict SLAs**, 2021 — arXiv:2104.05491. ✓verified. Closest hybrid prior art (static VM+FaaS traffic split — *not* runtime mode switching); anchor for the mode-switch novelty statement.
- ★★ **Multi-Objective Optimization of Consumer Group Autoscaling in Message Broker Systems**, 2024 — arXiv:2402.06085. ✓verified. Only academic consumer-tier scaling work found; Kafka-partition-based, so transfer to RabbitMQ needs an explicit argument.
- ★★ **Predictive Autoscaling in Cloud-Native and Federated Cloud-Edge Computing Environments: A Taxonomy and Future Directions**, 2026 — arXiv:2606.07046. ✓ID/title-verified. Up-to-date survey anchor for D2's related work.
- ★ Wanigasooriya & Ekanayake, **NimbusGuard: A Novel Framework for Proactive Kubernetes Autoscaling Using Deep Q-Networks**, *ICOIN 2026* (DOI 10.1109/ICOIN68469.2026.11480646; arXiv:2604.11017 ✓). The maximalist end of the design space we deliberately avoid.

**Evaluation methodology — statistics & benchmarking**
- ★★★ Hoefler & Belli, **Scientific Benchmarking of Parallel Computing Systems**, *SC '15* — DOI 10.1145/2807591.2807644. **(have)** Medians with nonparametric CIs; the reporting rules.
- ★★★ Maricq, Duplyakin et al., **Taming Performance Variability**, *OSDI '18* — open PDF at USENIX. Adaptive repetition counts to CI convergence; run-order randomisation.
- ★★★ Papadopoulos et al., **Methodological Principles for Reproducible Performance Evaluation in Cloud Computing**, *IEEE TSE* 47(8), 2021 — DOI 10.1109/TSE.2019.2927908. **(have)** SPEC RG P1–P8 — structure the methodology section on these.
- ★★★ Wen et al., **Unveiling Overlooked Performance Variance in Serverless Computing** — arXiv:2305.04309. ✓verified. FaaS run-to-run variance data that kills low-repetition designs.
- ★★ van der Kouwe et al., **SoK: Benchmarking Flaws in Systems Security**, *EuroS&P 2019* — DOI 10.1109/EuroSP.2019.00031 (arXiv:1801.02381). **(have)** The 22-crime pre-submission audit list.
- ★★ Arcuri & Briand, **A Hitchhiker's guide to statistical tests…**, *STVR* 24(3), 2014 — DOI 10.1002/stvr.1486. Mann-Whitney + Vargha-Delaney Â12 pairing.
- ★★ Kalibera & Jones, **Rigorous Benchmarking in Reasonable Time**, *ISMM '13* — DOI 10.1145/2464157.2464160. **(have)** Hierarchical repetition budgeting.
- ★★ Barrett et al., **Virtual Machine Warmup Blows Hot and Cold**, *OOPSLA 2017* — DOI 10.1145/3133876. **(have)** Changepoint-detected steady state; machine-state controls.
- ★★ Bulej et al., **Duet Benchmarking**, *ICPE 2020* — DOI 10.1145/3358960.3379132 (arXiv:2001.05811). **(have)** Same-hardware A/B interference design.
- ★★ Japke et al., **Investigating the Impact of Isolation on Synchronized Benchmarks**, *UCC 2025* — arXiv:2511.03533. ✓verified. Docker-mediated isolation worst under noise — motivates host-level cpusets.
- ★ Mytkowicz et al., **Producing Wrong Data Without Doing Anything Obviously Wrong!**, *ASPLOS '09* — DOI 10.1145/1508244.1508275. **(have)** Setup randomisation.

**Evaluation methodology — energy**
- ★★ Jay et al., **An experimental comparison of software-based power meters**, *CCGrid 2023* — OA on HAL (hal-04030223). **(have)** Cross-check protocol template for software meters vs physical.
- ★ **Green Metrics Tool** companion paper — arXiv:2506.23967. ✓verified. Adopt the methodology (idle baseline, measurement windows, per-phase energy), not the docker-compose harness.
- ★ CNCF blog, **Kepler, re-architected** (30/06/2026) — grey literature but load-bearing: documents eBPF removal, active-only CPU-time-proportional attribution, old multi-kW artefacts. ✓fetched.

**Traces, load generation & one-host emulation**
- ★★★ **How Does It Function? Characterizing Long-term Trends in Production Serverless Workloads** (Huawei), *SoCC '23* — DOI 10.1145/3620678.3624783 (arXiv:2312.10127). **(have)** The only public per-second FaaS trace — the burst-replay source.
- ★★★ **FaaSRail: Employing Real Workloads to Generate Representative Load for Serverless Research**, *HPDC '24* — DOI 10.1145/3625549.3658684 (OA author PDF). **(have)** The citable answer to "your scaled-down trace is arbitrary".
- ★★ Handigol et al., **Reproducible Network Experiments Using Container-Based Emulation** (Mininet-HiFi), *CoNEXT 2012* — DOI 10.1145/2413176.2413206. **(have)** Fidelity monitors — the one-host methodology anchor.
- ★★ **Kollaps: Decentralized and Dynamic Topology Emulation**, *EuroSys 2020* — DOI 10.1145/3342195.3387540 (arXiv:2004.02253). **(have)** tc-in-container-namespaces accuracy evidence.
- ★★ **Network Emulation in Large-Scale Virtual Edge Testbeds: A Note of Caution…**, 2022 — arXiv:2208.05862. ✓verified. netem scalability limits — cite to pre-empt fidelity objections (our ≤6-node topology is well inside the safe regime).
- ★★ Sassi, Jensen, Mortier, **Reckon-ing Kubernetes at the Edge using Emulated Clusters**, *TDIS workshop @ EuroSys 2025*, 7–12 — DOI 10.1145/3719159.3721222. **(have)** Direct methodological precedent for emulated K8s edge clusters — upgrade to cite in ADR-0003's defence.
- ★ Tools (docs, not papers): k6 arrival-rate executors + `dropped_iterations` discipline; wrk2 README caveats; **emqtt-bench** / MQTTLoader (*IEEE CCNC 2021*, **have**) for the MQTT path.

---

## ⬇ 2026 additions — TO DOWNLOAD (sweep dated 19/06/2026, Jan–Jun 2026 only)
All items below are **2026** and **not yet in the library** — please download. arXiv IDs are as-found (YYMM = month); confirm by title if an ID 404s. Novelty check: **no 2026 work couples an entanglement/ODTE quality signal to autoscaling, nor does serverless↔microservice switching on a Kubernetes DT platform** — the gap holds (re-confirmed by the 03/07/2026 citation-graph sweep, one unread red-alert noted there; see [related-work.md](../related-work.md#novelty-defence-updated-03072026)).

**Serverless DT platforms / self-calibrating DTs**
- ★★★ Nicolae et al., **OpenDT: Exploring Datacenter Performance and Sustainability with a Self-Calibrating Digital Twin**, *ICPE 2026* — arXiv:2604.11445. Self-calibrating DT with a telemetry→sim→calibration→SLO MAPE loop; model for our feedback-driven, energy-aware DT.
- ★★ Lee et al., **Distributed Event-Driven Serverless Platform for Multicluster IoT Environments**, *Sensors* 26(5):1718, 2026 (DOI 10.3390/s26051718). Event-driven FaaS beyond a single cluster — architectural reference.

**Predictive / proactive autoscaling (direct baselines for our D2)**
- ★★★ **Predictive Autoscaling in Kubernetes Microservices with KEDA and Time-Series Forecasting**, *J. Information Systems Eng. & Management* 11(1s), 2026. The closest published analogue to our "KEDA + forecasting" layer — a key baseline.
- ★★★ Shaikh, Reali, Femminella, **Mitigating Temporal Blindness in Kubernetes Autoscaling: An Attention-Double-LSTM Framework**, 2026 — arXiv:2603.28790. ✓ID-verified. Forecasting autoscaler (Perugia group); direct baseline.
- ★★ **Predictive Autoscaling for Node.js on Kubernetes**, 2026 — arXiv:2604.19705. Head-to-head predictive vs KEDA vs HPA — evaluation template.
- ★★ **MAS-H2: Hierarchical Multi-Agent System for Cloud-Native Autoscaling**, 2026 — arXiv:2603.07607. Policy→forecast→execute tiers; HPA baseline + framing.
- ★★ **Adaptive Serverless Resource Management via Slot-Survival Prediction & Event-Driven Lifecycle Control**, 2026 — arXiv:2604.05465. Predictive lifecycle control; Knative-KPA baseline.
- ★ **SPARK: Secure Predictive Autoscaling for Robust Kubernetes**, 2026 — arXiv:2603.26833 (predictive robustness; security out of scope). ★ **ORACL: LLM-based autoscaling for microservices**, 2026 — arXiv:2602.05292 (future direction).

**Cloud-to-edge continuum / DT freshness**
- ★★★ Farag & Stefanović, **Toward Efficient Deployment and Synchronization in Digital Twins-Empowered Networks**, 2026 — arXiv:2604.00566. ✓ID-verified. DRL DT placement + Age-of-Changed-Information update scheduling — adopt the freshness-as-control framing.
- ★★★ Jimenez Agudelo et al., **Towards Trustworthy 6G Network Digital Twins: Validating Counterfactual What-If Analysis in Edge Computing**, 2026 — arXiv:2604.14787. Validation method for DT-driven proactive scaling — use to defend that scaling improves entanglement.
- ★★ **Orchestrating Serverless Applications in the Edge-Cloud-Space Continuum: What Breaks and What's Next?** (Dustdar et al.), 2026 — arXiv:2605.04316. Position paper; motivation/gap framing.
- ★★ **EdgeWeaver: Accelerating IoT Application Development Across Edge-Cloud Continuum**, *IPDPS 2026* — arXiv:2604.09592. Hybrid abstraction over serverless↔stateful divide.

**Hybrid execution / function placement / surveys**
- ★★ Chen, Islam, Rodriguez, Buyya, **Adaptive Management of Microservices in Dynamic Computing Environments: A Taxonomy and Future Directions**, 2026 — arXiv:2604.25222. Related-work anchor for hybrid management.
- ★★ **Konflux: Optimized Function Fusion for Serverless Applications**, 2026 — arXiv:2601.11156. Local FaaS emulation + granularity decisions (echoes our single-machine setup).
- ★ **Provuse: Platform-Side Function Fusion**, 2026 — arXiv:2603.06170 · ★ **High-Performance Serverless: A Systematic Literature Review**, 2026 — arXiv:2601.09334 · ★ **Optimizing OpenFaaS on Kubernetes (runtime/distro comparison)**, 2026 — arXiv:2604.05496.

**Sustainability / energy**
- ★★ Tchakoute & Tadonki, **Energy-Aware Computing in the Year 2026**, 2026 — arXiv:2605.24569. Current umbrella survey for the sustainability framing (pair with KubeWatt/Kepler 2025 for attribution).

---

## Core — entanglement, base platform, proposal references
- ★★★ Wermann & Wickboldt, **KTWIN**, *Computer Networks* 2025 / arXiv:2408.01635. *(have)* + GitHub `github.com/Open-Digital-Twin`, `…/ktwin-article`.
- ★★★ Bellavista et al., **Exploiting microservices and serverless for DTs in the cloud-to-edge continuum**, *FGCS* 157, 2024 (DOI 10.1016/j.future.2024.03.052). *(have)*
- ★★★ Bellavista et al., **Measuring Digital Twin Entanglement in Industrial IoT**, *IEEE ICC 2023*, 5897–5903 (DOI 10.1109/ICC45041.2023.10278787). **(download — accepted manuscript free at CRIS UNIBO: `cris.unibo.it/bitstream/11585/953979/2/a968-bellavista%20final.pdf`)**
- ★★★ Bellavista et al., **ODTE: A Metric for Digital Twin Entanglement**, *IEEE OJCOMS* 5:2377–2390, 2024 (DOI 10.1109/OJCOMS.2024.3385659; **open access**). **(download — version-of-record layout free at SFERA UNIFE: `sfera.unife.it/bitstream/11392/2547650/1/ODTE_A_Metric_for_Digital_Twin_Entanglement.pdf`; equations already transcribed into [ADR-0005](../decisions/ADR-0005-odte-formula-resolved.md) — still fetch the PDF for `docs/literature/core/`)**
- ★★★ Bellavista et al., **An Entanglement-Aware Middleware for Digital Twins**, *ACM Trans. IoT* 5(4) Art. 25, 2024 (DOI 10.1145/3699520; **CC-BY**). **(download — typeset ACM PDF free at SFERA UNIFE handle 11392/2571491 — closest prior art)**
- ★★ Picone et al., **The Degree of Entanglement**, *IEEE CCNC 2024*, 736–744 (DOI 10.1109/CCNC51664.2024.10454629). **(download)**
- ★★ Bellavista et al., **Requirements and design patterns for adaptive, autonomous, context-aware DTs in Industry 4.0**, *Computers in Industry* 149:103918, 2023 — proposal ref [1]. **(download)**
- ★★ Vaezi et al., **Digital Twins from a Networking Perspective**, *IEEE IoT-J* 9(23):23525–23544, 2022 — proposal ref [4]. **(download)**
- ★★ Li et al., **Mobility-Aware Utility Maximization in DT-Enabled Serverless Edge Computing**, *IEEE TC* 73(7):1837–1851, 2024. *(have)*
- ★★ Kica et al., **CloudVVUQ**, *CCGrid 2023* / arXiv:2304.08190. *(have)*

## Open-source platforms & baselines
- ★★★ Robles, Martín, Díaz, **OpenTwins**, *Computers in Industry* 152:104007, 2023 (arXiv:2301.05560; `github.com/ertis-research/opentwins`). **(download — the microservice baseline)**
- ★★ **Eclipse Ditto** (`eclipse.dev/ditto`); ★★ **WLDT** (`github.com/wldt/wldt-core-java` — no ODTE code in core; the metric implementation is in the archived `github.com/fglmtt/2023-tiot-artifacts` — Prometheus histograms, the Collector's design precedent); ★ **DTaaS** (arXiv:2305.07244; `github.com/INTO-CPS-Association/DTaaS`).

## Serverless autoscaling, cold start, hybrid execution
- ★★★ Shahrad et al., **Serverless in the Wild**, *USENIX ATC 2020* (arXiv:2003.03423). *(have — histogram pre-warming)*
- ★★ **Cold Start Latency in Serverless: Systematic Review**, *ACM CSUR* 2024 (DOI 10.1145/3700875; arXiv:2310.08437).
- ★★ **AAPA: Archetype-Aware Predictive Autoscaler for Serverless on K8s**, arXiv:2507.05653, 2025.
- ★★ **Predictive Autoscaling with KEDA + time-series forecasting** (2026) and **Prophet+LSTM K8s autoscaling**, Frontiers CS 2025 (DOI 10.3389/fcomp.2025.1509165). **(the forecast→KEDA pattern used here)**
- ★★ **Orchestrating Serverless Functions in Hybrid Clouds**, arXiv:2410.06721. *(have)*
- ★ **DRe-SCale** (recurrent RL autoscaling), *IEEE TSC* 2024 (arXiv:2308.05937) — future work.
- ★ Snapshot/restore cold-start: **REAP** (arXiv:2101.09355), **FaaSnap** (EuroSys'22), **SPICE** (arXiv:2509.14292) — related work, not implemented locally.
- ★ **TokenScale** (arXiv:2512.03416) — hybrid proactive+reactive; **Pool-Based cold-start** (arXiv:1903.12221) — warm pools.
- ★ KEDA (keda.sh, RabbitMQ scaler) + Knative+KEDA RabbitMQ sandbox; Knative KPA-vs-HPA docs; KubeEdge DeviceTwin/DMI (CNCF).

## Freshness, edge placement & sustainability/energy
- ★★ **Age-of-Information and Energy Optimization in Digital Twin Edge Networks**, 2024/25 — joint freshness+energy (most on-point for H4+H5).
- ★★ Pijnacker et al., **Container-level Energy Observability in K8s (KubeWatt)**, arXiv:2504.10702, 2025. **(critical energy-measurement caveat)**
- ★★ **FaasMeter: Energy-First Serverless Computing**, arXiv:2408.06130, 2024.
- ★★ Amaral et al., **Kepler** (*IEEE CLOUD* 2023/24; `github.com/sustainable-computing-io/kepler`).
- ★ **DT-enabled AoI-aware scheduling for IIoT edge**, *Pervasive & Mobile Computing* 110:102083, 2025; **AoI-Aware Service Provisioning for DT Slicing**, *IEEE TMC* 2024.
- ★ **Cold Start vs Idle Carbon** (arXiv:2602.23935, 2026); **Carbon-aware K8s scheduling** survey (arXiv:2508.05949, 2025).
- ★ SmartWatts (arXiv:2001.02505) / Scaphandre — per-container power (RAPL caveats); *Impact of power consumption in containerized clouds*, *Computer Networks* 245:110371, 2024.

## Surveys & standards
- ★★ Crespi et al., **Survey of Network Digital Twin architecture for the Edge-Cloud Continuum**, *Computer Communications* 2025. **(primary continuum survey)**
- ★ **Survey of DT-Assisted Task Offloading**, *JNCA* 2024.
- ★ Microsoft **DTDL** spec (`github.com/Azure/opendigitaltwins-dtdl`); OASC/Microsoft **Smart City DTDL** ontology (the KTWIN use case).
- ★ Digital Twin Consortium **Capabilities Periodic Table** (v1.1, 2024); **ISO 23247** DT reference architecture.

## Framing, benchmarking & provenance (added after the deep round)
- ★★ Kephart & Chess, **The Vision of Autonomic Computing** (MAPE-K), *IEEE Computer* 2003 — frame the EAC as an autonomic loop.
- ★★ Ullah et al., **A control theoretical view of cloud elasticity**, *Cluster Computing* 2018; Lorido-Botran et al., **A Review of Auto-scaling Techniques**, *J. Grid Computing* 2014 — autoscaling taxonomy / stability vocabulary.
- ★ Hellerstein et al., **Feedback Control of Computing Systems**, Wiley 2004.
- ★★ Copik et al., **SeBS** (Middleware 2021); **ServiBench / "Let's Trace It"** (FGCS 2025, arXiv:2205.07696); Kuhlenkamp et al., **Benchmarking elasticity of FaaS** (2020) — benchmarking method; report elasticity/SLO, not just latency.
- ★★ **Azure Functions Traces** (`github.com/Azure/AzurePublicDataset`) — replay for realistic bursty load; **vSwarm/vHive** (`github.com/vhive-serverless/vSwarm`) runs locally.
- ★ Tools: **k6** (+`k6-operator` GA Sep 2025), **wrk2** (tail-latency, coordinated-omission-corrected).
- ★★★ Fizza et al., **QoE in IoT: a vision, survey and future directions**, *Discover IoT* 2021 (DOI 10.1007/s43926-021-00006-7; **open access**) — the origin of ODTE's timeliness/completeness notions; read alongside the ODTE paper.
- ★ **`knative-extensions/autoscaler-keda`** (alpha) — enabling mechanism to drive a Knative Service from KEDA (see [ADR-0004](../decisions/ADR-0004-controller-and-hybrid-switching.md)).

*Open-access/arXiv items are free; IEEE/ACM/Elsevier items need university library access (your supervisors' institutional access covers these).*
