# Background

> Part of the [thesis documentation](README.md). Prev: [Overview](overview.md) · Next: [Related work](related-work.md)

## Digital Twins and Industry 4.0
A Digital Twin is a dynamic virtual model of a real-world object, process or system that ingests distributed sensor data to mirror, analyse and act on its physical counterpart. Adoption spans manufacturing, smart cities, energy and healthcare. Modelling a DT requires describing entities and their relationships; the open **Digital Twin Definition Language (DTDL)** is the de-facto standard for this, but it describes *domain* models only — it says nothing about the *deployment* concerns (CPU/memory, scaling, routing) needed to actually run a twin.

## Serverless, microservices and the cloud-to-edge continuum
**Microservices** give modular, independently deployable components and good steady-state latency. **Serverless / FaaS** abstracts servers entirely and scales to zero, cutting idle cost and energy — at the price of **cold-start latency** when a function must spin up from zero. The **cloud-to-edge continuum** places compute along a spectrum from central cloud to edge micro-data-centres near devices, to meet latency and bandwidth constraints.

The central design tension the thesis lives in: *serverless is cheaper and greener but slower; microservices are faster but always-on.* Bellavista et al. (2024) measured this directly and found serverless DT deployments performing roughly an **order of magnitude worse in response time** than microservice equivalents — which is exactly why a **hybrid** approach is compelling.

## The base platform: KTWIN
KTWIN (Wermann & Wickboldt, *Computer Networks* 2025; arXiv:2408.01635) is, to its authors' knowledge, the first Kubernetes-based serverless DT platform built on open standards and cloud-native tooling.

- **Control plane:** a **KTWIN Operator** (Go, Kubebuilder) turns two custom resources — **Twin Interface** and **Twin Instance** (an *extended DTDL* that adds service settings, autoscaling and routing/persistence) — into all runtime objects. A **Twin Graph Service** caches the relationship graph in **Redis**.
- **Application plane:** an **Event Broker** (RabbitMQ via Knative Broker) routes **CloudEvents** by header; **Twin Services** are **Knative** serverless functions; **Dispatchers** convert protocols (MQTT↔AMQP↔HTTP); an **Event Store** (**ScyllaDB**) persists event history; **Prometheus + Grafana** for observability. An **SDK** (Go, Python) hides routing/graph complexity.
- **Evaluation:** a New York City Smart City scenario (OASC/Microsoft DTDL ontology) at 1/5/10/20 neighbourhoods. KTWIN reaches resource efficiency near the under-provisioned case while keeping performance near the over-provisioned case, with **cost savings of 60–80%** versus over-provisioning.

**KTWIN's own stated limitations (verbatim future work) — the opportunity space:**

| # | Limitation | Quantified in paper | Thesis relevance |
|---|------------|---------------------|------------------|
| L1 | Dispatchers don't autoscale; fixed CPU/mem | Bottleneck at **~350 req/s** (broker handled ~1800 req/s) | Predictive/queue-based dispatcher scaling |
| L2 | Cold start under scale-to-zero | **1–2 s** start-up latency | Hybrid mode-switching; warm pools |
| L3 | No edge deployment / plane distribution evaluated | — | Cloud-to-edge placement & migration |
| L4 | No ML / advanced analytics over the event store | — | AI-native Twin Services (optional) |
| L5 | MQTT routing limited by CloudEvents headers | — | MQTT 5 routing (minor) |
| L6 | No notion of synchronisation quality with the physical twin | — | **ODTE / entanglement-awareness (core)** |

## Cyber-Physical Entanglement and ODTE — the proposal's signature concept
The binding proposal stresses that current DT platforms treat twins as *passive* data-mirrors and lack a **unified metric for cyber-physical entanglement** — how faithfully and promptly the digital twin reflects its physical counterpart. Bellavista/Picone et al. formalised this as **ODTE — Overall Digital Twin Entanglement** — a normalised [0,1] score patterned on manufacturing OEE, defined **per communication direction** (PT→DT for state updates, DT→PT for actions) with the timeliness factor an empirical quantile-rank against a per-twin desired-timeliness threshold ([ADR-0005](decisions/ADR-0005-odte-formula-resolved.md) has the exact closed forms, transcribed from the version-of-record PDF). An *entanglement-aware middleware* (ACM TIoT, 2024) later exposed ODTE to an orchestrator that reconfigures containerised twins through Kubernetes — but coarse-grained deployment adaptation on the Java **WLDT** stack, *not* autoscaling, and *not* on a serverless platform. **No open serverless DT platform today measures ODTE or uses it to drive scaling, execution-mode or placement decisions.** That is the precise, defensible gap this thesis fills (wording matters — see the [novelty defence](related-work.md#novelty-defence-updated-03072026)). The metric and how it is computed inside the platform are in [design.md](design.md#the-odte-metric-made-concrete).
