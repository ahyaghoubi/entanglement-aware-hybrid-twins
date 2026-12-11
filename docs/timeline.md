# Timeline (fresh 6-month plan)

> Part of the [thesis documentation](README.md). Prev: [Evaluation](evaluation.md) · Next: [Risks](risks.md)

The proposal's original schedule (Persian 1403/10–1404/06 ≈ Jan–Sep 2025) has passed. Below is a fresh 6-month plan from **01/07/2026**, preserving the proposal's five phases. Writing runs in parallel from Phase 2 (write as you go).

| Phase | Proposal phase | Dates (DD/MM/YYYY) | Output |
|------|----------------|--------------------|--------|
| P0 | Literature review | 01/07/2026 – 31/07/2026 | Annotated bibliography, locked ODTE definition, ADRs, gap statement |
| P1 | Experiment setup | 01/08/2026 – 31/08/2026 | KTWIN reproduced locally; **baseline metrics**; ODTE Collector + Grafana |
| P2 | Experiment execution (build) | 01/09/2026 – 15/10/2026 | KEDA scaling; `executionMode` hybrid; EAC rule policy |
| P3 | Experiment execution (extend) | 16/10/2026 – 15/11/2026 | Edge tier + placement (scaled-back); optional predictive/anomaly service |
| P4 | Data analysis | 16/11/2026 – 15/12/2026 | Full scenario matrix run; statistical analysis; plots mapped to H1–H5 |
| P5 | Finalisation & defence | 16/12/2026 – 31/12/2026 | Manuscript finalised; defence preparation; defence (date subject to faculty scheduling) |

**On writing:** the manuscript is drafted **incrementally from P2 onward** (background and method chapters first, results as they land), so P5 is *finalisation*, not first-draft writing — the two-week window is realistic only on that assumption. Defence scheduling depends on the faculty calendar and may fall after 31/12/2026; build in slack.

**Milestones/gates:** **M1** baseline reproduced + p95 latency reference pre-registered (end P1) — go/no-go for scope; **M2** EAC closing the loop on ODTE (mid P2); **M3** results frozen (end P4).

**M1 is complete (12/09/2026).** The baseline was reproduced on 03/09/2026 and the analysis plan — including the p95 margin M1 names, and a decision rule for every other hypothesis — was pre-registered at a named commit before any measurement existed: [pre-registration.md](pre-registration.md), [ADR-0017](decisions/ADR-0017-h1-latency-margin.md). **M2 was achieved on 11/09/2026.**

## Status against this plan (22/09/2026)

Work has run ahead of the schedule in one dimension and not at all in another,
which changes what the remaining risk looks like:

- **P0 is complete, and then some.** The literature sweep closed (39 papers, no unread novelty-critical items), the ODTE definition is locked from the primary source ([ADR-0005](decisions/ADR-0005-odte-formula-resolved.md)), and the seven open questions are now decided with reversal triggers ([ADR-0006–0013](decisions/)).
- **Much of P2's software exists already.** The collector, controller, forecaster, twin services, campaign harness and statistics pipeline are built and offline-verified, because none of that needed a cluster. Steps 2–5 and 7–8 of the [build order](implementation.md#build-order-incremental-each-independently-testable) are therefore wiring-and-measuring tasks, not design tasks.
- **P1 and the core of P2 are complete.** KTWIN was reproduced on k3d, M1 was completed, the execution-mode operator change and EAC closing loop were live-exercised, and the harness can collect from a real cluster. The critical path is now securing the Linux x86-64 measurement machine, installing the real load generators, and running the campaign; laptop timings remain explicitly invalid as results.

The practical consequence for scheduling: protect the P1 window, and use the M2
gate to drop the contingent extensions ([ADR-0006](decisions/ADR-0006-scope-lock.md))
rather than to compress P4.
