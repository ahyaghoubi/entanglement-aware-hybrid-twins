# ADR-0003: Edge emulation approach

Date: 19/06/2026 · Status: **proposed** (decide before the edge phase, P3)

## Context
RQ4 needs a cloud-to-edge topology, but there is **no real edge hardware** — it must be emulated on one machine ([evaluation.md](../evaluation.md)). The edge work is a *scaled-back, contingent* extension ([design.md](../design.md), D3).

## Options
1. **KubeEdge** — realistic cloud/edge split, offline-capable edge, device twins/DMI; heavier to set up.
2. **Labelled nodes + `tc netem`** — cheap: tag node groups `tier=cloud`/`tier=edge` in k3d/kind and shape the inter-tier link (latency/loss) with `tc netem`. Less realistic, much lighter.

## Decision (proposed)
Use **labelled nodes + `tc netem`** as the primary (cheap, reliable, single-machine-friendly), and treat **KubeEdge** as an optional realism upgrade only if the timeline allows. Either way, placement is decided by the EAC from ODTE + latency.

## Consequences
- Emulation vs real edge is an external-validity threat — state it.
- If the edge phase is cut, RQ4 and the placement facets of H2/H4 drop; the core mechanisms still stand ([evaluation.md](../evaluation.md#traceability-rq--hypothesis--mechanism--experiment--metric)).

## Addendum (03/07/2026) — supporting precedent found
- Emulated-Kubernetes-edge methodology is now citable: Sassi, Jensen & Mortier, *Reckon-ing Kubernetes at the Edge using Emulated Clusters*, TDIS workshop @ EuroSys 2025 (DOI 10.1145/3719159.3721222; existence verified).
- netem fidelity framing: Kollaps (EuroSys 2020) evidences tc-in-container-namespace accuracy at moderate scale; arXiv:2208.05862 documents netem limits at *large* scale (hundreds of links) — our ≤6-node topology is well inside the safe regime, and each campaign calibrates injected delay/loss anyway ([evaluation.md](../evaluation.md#method--rigour)). Decision unchanged.
