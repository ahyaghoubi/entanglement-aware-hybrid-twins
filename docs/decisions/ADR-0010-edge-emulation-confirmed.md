# ADR-0010: Edge emulation confirmed — labelled nodes + `tc netem`, KubeEdge off the critical path

Date: 02/09/2026 · Status: **accepted (provisional — supervisor confirmation pending, [open-questions.md Q5](../open-questions.md))** · Supersedes [ADR-0003](ADR-0003-edge-emulation.md)

## Context
[ADR-0003](ADR-0003-edge-emulation.md) proposed labelled node groups plus `tc netem` as the primary approach with KubeEdge as an optional realism upgrade, and its 03/07/2026 addendum found the supporting precedent (Reckon, TDIS @ EuroSys 2025; Kollaps, EuroSys 2020; the large-scale netem limits paper that does not bite at ≤6 nodes). What remained was to accept emulation as *sufficient* and to remove the ambiguity that KubeEdge still created elsewhere in the documentation — [overview.md](../overview.md) still said the edge tier was emulated "with KubeEdge", which contradicted [evaluation.md](../evaluation.md#testbed).

## Decision
1. **Emulated edge is accepted as sufficient** for the contingent RQ4 facet, given there is no edge hardware and the alternative is dropping the dimension entirely.
2. **The mechanism is: two labelled node groups (`tier=cloud`, `tier=edge`) in k3d, with `tc netem` shaping the inter-tier link.** Topology capped at six emulated nodes.
3. **KubeEdge is removed from the critical path** and from the prose everywhere. It is named as future work / a realism upgrade only. Rationale: KubeEdge-inside-k3d is undocumented territory ([evaluation.md](../evaluation.md#testbed)), and it would consume the same P3 window that [ADR-0006](ADR-0006-scope-lock.md) already earmarked as droppable.
4. **Impairment is calibrated, not assumed.** Injected delay and loss are verified against configured values with ping/iperf3 before each campaign, applied in both directions (qdiscs shape egress only), and the calibration record is attached to every run. A campaign whose calibration is out of tolerance is repeated, not reported.
5. **The placement action stays one action**, per [ADR-0006](ADR-0006-scope-lock.md): move a latency-critical, below-target interface toward the edge tier, behind a configuration flag, with the migration count reported.

## Consequences
- The `tc netem` profiles and the calibration script live in `experiments/configs/netem/` and are part of the artefact, so the emulation is reproducible rather than described.
- External validity is bounded explicitly in the manuscript: emulated links on one kernel, no radio effects, no real device mobility, no site failures. The claim is about the *controller's* response to latency, not about edge deployment in the field.
- [overview.md](../overview.md) and any other text mentioning KubeEdge as the mechanism must be corrected to match this ADR.

## Reversal trigger
Reverse if a real second machine or edge device becomes available before P3, in which case a two-machine topology replaces netem for the inter-tier link (and the single-machine clock-offset argument in [evaluation.md](../evaluation.md#threats-to-validity) must be re-examined, because that argument depends on one shared kernel clock).
