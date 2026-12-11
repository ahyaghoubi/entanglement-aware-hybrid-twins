# ADR-0017: The H1 latency margin is 1.5× the over-provisioned baseline

Date: 12/09/2026 · Status: **accepted (pre-registered — see Reversal trigger for the only permitted change)**

## Context

[problem.md](../problem.md)'s H1 requires that end-to-end p95 latency stay
"within a **pre-registered margin** of the over-provisioned baseline (set at
M1 before result-gathering)". [timeline.md](../timeline.md) makes fixing that
margin half of the M1 milestone. The margin had never been set, and M1 was
therefore incomplete — while the other half of it, reproducing the baseline,
had long since been done.

This is the one number in the evaluation whose choice most directly decides
whether the thesis's headline hypothesis passes. It has to be fixed before any
measurement exists, and it has to be justified rather than picked.

Three facts constrain the choice.

1. **The reference is a floor, not a typical configuration.** The
   over-provisioned baseline runs every twin always-on with generous replicas.
   It is the lowest latency this platform can produce. Comparing against it is
   deliberately demanding: there is no headroom in the reference for the
   treatment to exploit.
2. **The published serverless penalty is about an order of magnitude.**
   \citet{bellavista2024exploiting} measured serverless digital-twin
   deployments performing roughly 10× worse in response time than microservice
   equivalents. That is the failure mode the hybrid exists to avoid, and it is
   the empirical motivation for the whole design ([design.md](../design.md)).
3. **A margin near 1.0 is self-defeating.** A hybrid that never lets a twin
   scale to zero has no cold starts and would match the over-provisioned
   baseline almost exactly — but it would then *be* the over-provisioned
   baseline, and H1's cost clause (pod-seconds no worse than KTWIN-vanilla)
   would fail instead. The two clauses of H1 pull against each other by
   design, which is the point of having both.

There is also a structural property of the metric worth naming, because it
shapes how much the exact value matters. KTWIN's documented cold start is
1–2 s against a warm path in the tens of milliseconds — two orders of
magnitude. p95 latency is therefore close to **bimodal**: either cold starts
land inside the 95th percentile, in which case the ratio is enormous, or the
controller keeps the hot twins warm and the ratio is near 1. A margin
anywhere in the range 1.2–3 will usually discriminate identically. What
matters is that the value is defensible and fixed, not that it is finely
tuned.

## Decision

**The H1 non-inferiority margin is 1.5× the over-provisioned baseline's
p95 latency**, decided from the **upper bound of the 95% bootstrap confidence
interval on the ratio of medians**, one-sided.

Registered as
`H1-latency-p95-non-inferiority` in
[`experiments/matrix/pre-registration.json`](../../experiments/matrix/pre-registration.json),
evaluated over the three load-shape scenarios, at commit `5732ac2d` — before
any measurement existed.

Why 1.5 specifically:

- It is **decisively better than the published serverless penalty**, by
  roughly a factor of six. Passing it is therefore a substantive claim about
  the hybrid, not a restatement that serverless is slower.
- It **leaves genuine room for scale-to-zero** on cold twins, so H1's cost
  clause remains satisfiable at the same time. A margin that forced the
  controller to keep everything warm would make H1 unpassable as a whole.
- H1's own wording restricts the claim to **"non-real-time industrial
  applications"**. That restriction is what makes a 50% latency margin an
  acceptable engineering trade at all; it would not be acceptable for hard
  real-time, and this thesis does not claim it would be.

Two consequences of deciding on the interval rather than the point estimate,
stated because they are the substance of the decision:

- A treatment arm whose median ratio is comfortably inside 1.5 but whose
  interval runs past it **fails**. The data have not established
  non-inferiority, and "we could not tell" must not be recorded as "we
  passed". There is a named regression test for this exact case.
- A non-significant Mann-Whitney result is **not** an acceptable route to
  passing H1. Absence of evidence of a difference is not evidence of
  equivalence, and the confidence interval on the contrast is what answers
  the question H1 actually asks.

## Consequences

- M1 is complete. The campaign can be run without the success criterion being
  in question afterwards.
- The margin cannot now be adjusted to suit the results. That is the entire
  purpose, and it cuts both ways: if `ours-rule` lands at 1.6× the
  over-provisioned baseline, **H1 fails**, and the thesis reports that H1
  failed. A hypothesis that cannot fail was never a hypothesis.
- The plan additionally registers throughput (margin 1.05) and pod-seconds
  (margin 1.10) non-inferiority criteria for H1's other two clauses, so the
  hypothesis is decided as a whole rather than on its latency clause alone.
- Because the metric is close to bimodal, a *failure* here will almost
  certainly mean cold starts reached the 95th percentile — which is
  diagnostically useful and points directly at the controller's warm-path
  policy rather than at the margin.

## Reversal trigger

**One permitted change, and only before any measurement exists.** If the
over-provisioned baseline's own p95 turns out to be dominated by a fixed
platform cost — broker and dispatcher latency that every arm pays
identically — then the ratio is compressed toward 1 for every arm and cannot
discriminate between them. In that case, and only in that case, switch to an
**absolute** margin derived from the per-twin desired-timeliness budget
(the `T_d` values of [ADR-0005](ADR-0005-odte-formula-resolved.md)), re-register
under a bumped plan version, and record the change in
[pre-registration.md](../pre-registration.md)'s Deviations section.

After measurement exists, this margin does not change. A deviation may be
*recorded* alongside it, with both the original and revised verdicts reported,
but the original verdict stands as the pre-registered one.

## Related

- [ADR-0011](ADR-0011-rule-based-core-predictive-extension.md) — why the
  primary system under test for H1 is `ours-rule` and not `ours-predictive`.
- [ADR-0015](ADR-0015-where-the-campaign-runs.md) — why no measurement exists
  yet, and therefore why this margin could still be registered honestly.
- [ADR-0016](ADR-0016-live-collection-and-unmeasured-inputs.md) — why an
  unmeasured metric is absent rather than zero, which is what lets an
  under-powered criterion report "insufficient data" instead of a verdict.
