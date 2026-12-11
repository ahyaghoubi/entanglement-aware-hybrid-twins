# Methodology

> Part of the [thesis documentation](README.md). Prev: [Design](design.md) · Next: [Implementation](implementation.md)

The work follows a **design-science / experimental systems** method, matching the proposal's methodology (study the problem → analyse approaches → implement → evaluate in cloud and edge conditions):

1. **Literature & artefact study.** Consolidate the [reading list](literature/reading-list.md), read KTWIN's code, the Bellavista cloud-to-edge model, the ODTE definition and the entanglement-aware middleware. Produce an annotated bibliography and a precise gap statement.
2. **Design.** Specify the ODTE model, CRD extensions, EAC policy and hybrid execution. Record decisions as [ADRs](decisions/).
3. **Build.** Stand up KTWIN locally; add the ODTE Collector, CRD fields, EAC and KEDA integration incrementally, each behind a flag so baselines remain runnable.
4. **Evaluate.** Run the scenario matrix ([evaluation.md](evaluation.md)) against baselines; collect performance, ODTE, adaptability and energy metrics; analyse statistically.
5. **Synthesise & write up.** Map results to H1–H5, discuss threats to validity, write the thesis.

Reproducibility is a first-class goal: everything scripted, versioned, and runnable on one machine with documented seeds and configs. The bar is fixed explicitly in [ADR-0012](decisions/ADR-0012-venue-and-artefact-bar.md) so it stops being a moving target — one command runs the whole offline suite on a bare interpreter with no third-party runtime dependencies, one command re-runs the collector's accuracy validation, every component version sits in one file, the run matrix and scenarios are data rather than prose, and no measured data is ever committed. [reproduction.md](reproduction.md) is the procedure.

**A note on the order in which this was done.** Steps 2 and 3 overlapped more than the list suggests: the parts of the build that need no cluster — the ODTE Collector and its accuracy harness, the controller's policy core, the forecaster, the campaign harness and the statistics pipeline — were written and unit-tested during the design phase. The KTWIN reproduction, core deployment layer, EAC, live collection path, and execution-mode switch were then exercised on the development cluster. The remaining work is the controlled campaign and any scope-gated extensions; see the build-order table in [implementation.md](implementation.md#build-order-incremental-each-independently-testable).
