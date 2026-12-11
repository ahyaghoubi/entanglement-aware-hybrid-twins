# Overview

> Part of the [thesis documentation](README.md). Next: [Background](background.md) · [Related work](related-work.md) · [Problem & questions](problem.md)

**Title (binding):** Enhancing the Use of Serverless Computing in Digital Twins
**عنوان:** بهبود استفاده از محاسبات بدون سرور در دوقلوی دیجیتال

**Student:** Amirhossein Yaghoubi — MSc, Computer Engineering (Software)
**Supervisor:** Dr Morteza Yousef Sanati · **Advisor:** Dr Reza Mohammadi
**Research type:** Applied · **Credits:** 6 · **Planned duration:** 6 months
**Base paper (anchor):** KTWIN — *A Serverless Kubernetes-based Digital Twin Platform* (Wermann & Wickboldt; *Computer Networks*, 2025; preprint arXiv:2408.01635, 2024)

## Executive summary

Digital Twins (DTs) are live virtual replicas of physical assets used for monitoring, prediction and control in Industry 4.0. Running them well across the **cloud-to-edge continuum** is hard: workloads are bursty, networks are unreliable, and operators must trade latency against cost. **Serverless computing** (scale-to-zero functions) is an attractive fit — it abstracts infrastructure and bills per use — but it pays a latency penalty (cold starts) and, in current DT platforms, lacks any notion of *how well the twin is actually tracking its physical counterpart*.

The thesis takes **KTWIN** — the first open-source Kubernetes/Knative serverless DT platform — as its base and extends it in a direction the binding proposal explicitly calls for but KTWIN does not address: making the platform **entanglement-aware**. Concretely, the work (1) introduces the **Overall Digital Twin Entanglement (ODTE)** metric (Timeliness × Reliability × Availability) as a first-class, continuously measured runtime signal inside the platform, and (2) uses that signal, together with broker queue depth, to drive **proactive, adaptive resource management** — choosing per twin-type whether a service runs as a low-latency long-lived **microservice** or a cost-saving scale-to-zero **serverless function**, and scaling event dispatchers *before* they saturate (KTWIN's documented ~350 req/s bottleneck). The result is a **hybrid microservices + serverless** DT platform that keeps entanglement high while preserving serverless cost and energy savings.

Evaluation is organised around the proposal's five hypotheses — Performance, Adaptability, Deployment Efficiency, Cyber-Physical Entanglement (ODTE) and Sustainability — using a scaled-down Smart City scenario on a single machine, with the edge tier emulated by labelled `tier=cloud`/`tier=edge` node groups and a calibrated `tc netem` link ([ADR-0010](decisions/ADR-0010-edge-emulation-confirmed.md); KubeEdge was considered and left off the critical path).

## Expected contributions and novelty

1. **The first open Kubernetes-native *serverless* DT platform whose autoscaling, serverless↔microservice deployment-mode and placement decisions are jointly and *proactively* driven by ODTE plus queue signals and forecasting, to our knowledge** — closing KTWIN's entanglement-blindness and operationalising the proposal's cyber-physical-entanglement theme. (Worded precisely: the ODTE authors' own line already actuates *reactive* migration and vertical scaling from entanglement on an always-on, non-serverless stack — the deltas are serverless economics, mode switching, proactivity, platform scale and energy; see the [novelty defence](related-work.md#novelty-defence-updated-03072026).)
2. **A hybrid serverless/microservice execution model for DT services**, empirically quantifying the latency/cost/energy trade-off Bellavista identified, *inside one platform* rather than across separate prototypes.
3. **Proactive, queue-depth/forecast-driven scaling** that removes KTWIN's ~350 req/s dispatcher bottleneck and reduces cold-start impact.
4. **A scaled-back cloud-to-edge placement** driven by ODTE/latency.
5. **A reproducible, single-machine evaluation methodology** for serverless DT platforms tied to five concrete hypotheses, plus open artefacts.

Positioning against the closest work is in [related-work.md](related-work.md); the design that delivers these is in [design.md](design.md).

## Hard constraint that shapes everything
**All experiments must run on a single local machine** (no lab cluster, no cloud budget). Every design and evaluation choice is sized to that reality, with a clear path to scale up later. See [evaluation.md](evaluation.md) and [risks.md](risks.md).
