# ADR-0007: Keep KTWIN's Smart City workload, plus one actuating manufacturing twin

Date: 02/09/2026 · Status: **accepted (provisional — supervisor confirmation pending, [open-questions.md Q2](../open-questions.md))**

## Context
The binding proposal frames the work in Industry 4.0 terms, while the base platform's published evaluation uses a **Smart City** scenario whose artefacts are open (DTDL/CRD definitions, sample services, containerised MQTT publishers — see [implementation.md](../implementation.md#reproducing-ktwin-p1--concrete-starting-point)). The open question was whether to switch to a smaller IIoT/manufacturing scenario to match the proposal's framing.

Three forces:
- **Comparability is the experiment.** RQ2 and RQ3 are *versus KTWIN-vanilla*. Changing the workload destroys the one baseline that is published, reproducible and defensible, and replaces it with a workload only this thesis has ever run.
- **A new scenario costs P1, buys no novelty.** Writing an IIoT scenario means new twin interfaces, new device publishers, new update-period calibration — weeks — and the contribution is in the *control plane*, not the domain model.
- **But the monitoring-only workload has a real gap:** with no actuation path, the DT→PT direction of ODTE (Eqs. 7–11, [ADR-0005](ADR-0005-odte-formula-resolved.md)) is not measurable at all, and the Industry 4.0 framing stays rhetorical.

## Decision
1. **Keep KTWIN's Smart City scenario as the primary workload**, at the scaled-down sizes already planned (1 and 5 neighbourhoods, 24 h → 24 min compression). All headline comparisons are made on it.
2. **Add exactly one manufacturing-flavoured twin interface** as the actuating showcase: a machine twin with a strict desired timeliness `T_d`, a command path (DT→PT) and heartbeats. It serves three purposes at once — it is the D4 showcase from [ADR-0006](ADR-0006-scope-lock.md), it makes the DT→PT direction of ODTE measurable ([ADR-0008](ADR-0008-odte-reporting-policy.md)), and it gives the proposal's Industry 4.0 framing a concrete artefact rather than a claim.
3. **The added twin is not part of the baseline comparison.** KTWIN-vanilla has no equivalent, so it is reported as a separate, single-system demonstration (RQ1 measurement fidelity in the DT→PT direction), never as a Ours-vs-theirs result.
4. **Domain framing is stated honestly in the manuscript:** the mechanisms are domain-neutral; the evaluation workload is a smart-city trace because that is what the base platform published; the manufacturing twin demonstrates the actuation path. No claim is made that the results transfer to a real factory.

## Consequences
- `T_d` values come from each interface's nominal update period, unchanged from [ADR-0005](ADR-0005-odte-formula-resolved.md) §4 — including the new machine twin, whose period is declared in the scenario definition before any results are gathered.
- The scenario inventory in `experiments/scenarios/` carries both the smart-city interfaces and the single machine twin, with the latter flagged `showcase: true` so it cannot leak into baseline aggregates by accident.
- Heartbeat plumbing is needed only for that one interface, which keeps Eqs. (10)–(11) cheap to support. The ODTE Collector already implements the DT→PT direction behind a per-interface flag.
- External validity is bounded and must be said plainly: 1–5 neighbourhoods, one machine twin, one machine.

## Reversal trigger
Reverse if KTWIN's Smart City artefacts turn out to be unusable in P1 (repos last updated early 2025 — [risks.md](../risks.md) tracks the drift risk). In that case the fallback is a synthetic workload *derived from* the published scenario's update periods and neighbourhood structure, with the comparability loss reported as an external-validity threat, not a smaller IIoT scenario built from scratch.
