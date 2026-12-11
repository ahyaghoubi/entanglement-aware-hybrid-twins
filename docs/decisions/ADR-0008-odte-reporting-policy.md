# ADR-0008: ODTE reporting policy — PT→DT is the controlled variable, the pair is never collapsed

Date: 02/09/2026 · Status: **accepted (provisional — supervisor confirmation pending, [open-questions.md Q3](../open-questions.md))**

## Context
[ADR-0005](ADR-0005-odte-formula-resolved.md) settled the *formula* from the version-of-record primary source. What remained was the *reporting* policy: which direction is the controlled variable, what is reported when a twin has no actuation path, and how aggregates are presented. Six published operationalisations of the metric now exist across five papers ([ADR-0005](ADR-0005-odte-formula-resolved.md) addenda), including one that collapses the per-direction pair into a single number — precisely what Eq. (12) forbids — so being explicit here is part of the contribution, not bookkeeping.

## Decision
1. **`ODTE_PT→DT` is the primary controlled variable** for every comparative claim (H4). It is what the EAC's targets are set against, and what the degradation experiments move.
2. **`ODTE_DT→PT` is reported only for the actuating showcase twin** introduced in [ADR-0007](ADR-0007-use-case.md), as a single-system measurement-fidelity demonstration. For every monitoring-only interface, the DT→PT direction is reported as **out of evaluated scope**, with the reason (no digital actions exist), never as a missing value and never as 1.0.
3. **The pair is never collapsed.** No table, plot, aggregate or API in this thesis may present a single number spanning both directions. The collector's snapshot API keeps `pt_to_dt` and `dt_to_pt` as separate keys, and the Prometheus series carry a `direction` label. Where a two-way summary would be convenient, the two values are printed side by side.
4. **`A = 1` in the PT→DT direction is reported as the published definition**, with the primary-source quotation, and *not* as a testbed simplification. Device drop-out is visible in `R`, as the source intends.
5. **Aggregates are reported alongside, never instead of, per-instance values**, per direction, in two views: the unweighted mean across instances of an interface, and the **minimum** (the weakest-link view, which is the semantics the product form was chosen for). Both are labelled; neither is called "the ODTE".
6. **The window is 5 minutes by default** (the primary source's running example), and the evaluation includes a sensitivity check at a shorter and a longer window so the choice is not load-bearing.

## Consequences
- The implementation matches this policy by construction: the collector exposes `ktwin_odte{direction=...}` and refuses to emit a combined figure; the recording rules in `src/manifests/platform/` compute Eq. (4) per direction from the `T_d`-bounded histogram.
- The manuscript gains a short subsection contrasting the six published operationalisations and stating which one is implemented and why — the methodological contribution [ADR-0005](ADR-0005-odte-formula-resolved.md) identified.
- A reader wanting a single scalar for ranking systems will not find one. That is deliberate; the cost is that H4 comparisons need two rows where one would have been tidier.

## Reversal trigger
Reverse the *scope* of item 2 (not items 3–4) if the actuating showcase is descoped at the M2 gate ([ADR-0006](ADR-0006-scope-lock.md)), in which case the DT→PT direction is dropped entirely and stated as such. Items 3 and 4 follow from the primary source and do not depend on scope.
