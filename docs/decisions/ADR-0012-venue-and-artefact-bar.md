# ADR-0012: Thesis first; one workshop paper on the ODTE resolution; a fixed artefact bar

Date: 02/09/2026 · Status: **accepted (provisional — supervisor confirmation pending, [open-questions.md Q7](../open-questions.md))**

## Context
The open question was whether to aim at a workshop/conference paper alongside the thesis, since it changes the rigour bar and how much artefact polish is justified. Two considerations decide it:

- **The rigour bar is already set at publication level** and cannot be lowered: [evaluation.md](../evaluation.md#method--rigour) commits to adaptive repetition counts, nonparametric tests with Holm correction, effect sizes with confidence intervals, interleaved run order and steady-state detection. That work is done for the thesis regardless.
- **There is a genuinely publishable standalone result that does not depend on the campaign succeeding:** six published operationalisations of ODTE now exist across five papers ([ADR-0005](ADR-0005-odte-formula-resolved.md) addenda), including one that collapses the per-direction pair the primary source forbids. The formula resolution plus a validated in-platform collector is a contribution on its own, and it is finished (implemented and self-validated) before any comparative result exists.

## Decision
1. **The thesis is the deliverable.** Nothing in the schedule ([timeline.md](../timeline.md)) moves for a paper.
2. **One target paper: a short/workshop paper on the ODTE measurement contribution** — the formula ambiguity across the published corpus, the resolved closed forms, the in-platform collector design (histogram bucketed at `T_d` so Eq. (4) is exact in PromQL), and the synthetic-trace validation of its accuracy. It needs RQ1 only, so it is not hostage to the campaign.
3. **Submission gate: after M3 (results frozen).** No submission before the results freeze, so nothing gets written that later contradicts the thesis.
4. **A full-length systems paper on the hybrid controller is explicitly deferred** to after the defence. Its claim depends on beating a drain-time reactive baseline, which is not known yet ([ADR-0011](ADR-0011-rule-based-core-predictive-extension.md)).
5. **The artefact bar is fixed now, so it stops being a moving target.** The repository must, by M3: run its whole offline test suite with one command on a bare Python 3.10+ interpreter with no third-party runtime dependencies; reproduce the RQ1 validation with one command; pin every component version in one file; carry the run matrix, scenarios and analysis pipeline as data and code rather than prose; and contain **no committed run records or result tables** (they are regenerated, and CI enforces their absence). Polish beyond that — a Docker image, a one-click cluster, a demo video — is out of scope.
6. **Authorship and venue are the supervisor's call.** This ADR fixes *what is publishable and when*, not where.

## Consequences
- The offline CI workflow exists to defend item 5 continuously rather than at the end.
- Writing runs in parallel from P2 as [timeline.md](../timeline.md) already assumes; the paper reuses the thesis's own background and measurement sections, so its marginal cost is small.
- If the campaign underdelivers, there is still a submittable contribution. That is the point of choosing the measurement paper over the controller paper.

## Reversal trigger
Reverse if the supervisor wants no publication attempt (then item 2 is dropped and the artefact bar in item 5 stands as-is, because the thesis needs it anyway), or if the controller results turn out strong and early enough that a full paper becomes the better first target — a judgement to make at M3 with results in hand, not now.
