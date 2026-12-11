# ADR-0027: How the adaptive repetition rule is applied after the base campaign

Date: 02/10/2026 · Status: accepted (provisional), after the base campaign's convergence check and before any extension run

## Context

[evaluation.md](../evaluation.md#method--rigour) commits to adaptive
repetition: start at 10 runs per scenario × system cell and continue until
the bootstrap 95% CI half-width falls below a pre-declared fraction of the
point estimate. `run-matrix.json` fixes the numbers: the median within 10%,
the p95 within 20%, at most 40 runs per cell.
[`analysis/adaptive.py`](../../experiments/analysis/adaptive.py) implements
the test for one sample. Nothing applied it to a real campaign: the matrix's
own `doc_ref` leaves continuation to "a campaign-driver decision".

The base campaign (seed 29092026, 210 runs, every record valid) finished on
02/10/2026. Applying the rule to every cell a pre-registered criterion
compares raised three cases the rule does not define:

1. **Constant cells.** `manual_interventions` and `manual_tuning_actions`
   took the same value in all ten runs of every cell they were measured in.
   The CI is zero wide, but `adaptive.py` returns an infinite fraction for a
   zero point estimate, so the rule as written would call for runs until the
   cap, with nothing for them to narrow.
2. **Censored cells.** `reaction_time` is unavailable for a run with no
   reaction ([ADR-0018](ADR-0018-degradation-injection-and-reaction-time.md)),
   so `keda-reactive-strongest` has fewer than ten values in both scenarios
   that use it. Runs and values are not the same count there, and more runs
   do not guarantee more values.
3. **A zero point estimate on a non-constant sample.** One `reaction_time`
   cell has a median of exactly zero, where a fractional target is undefined.

Extra runs also raise a design question. The campaign runs in blocks
(`harness/matrix.py`): every arm twice per block, forward then reversed, with
one arrival seed per block, so drift across a block falls on every arm
equally. Extra runs come days after the base campaign.

These decisions were made after the convergence fractions were computed and
before the session that made them read any verdict or metric value. The
fractions show how wide each cell's interval is, not where it is.

## Decision

The rule is applied by
[`analysis/repetitions.py`](../../experiments/analysis/repetitions.py) and driven on
the measurement machine by
[`campaign/adaptive.py`](../../experiments/campaign/adaptive.py), as follows.

1. **Only confirmatory criteria drive extra runs.** Exploratory criteria are
   reported and never decide a hypothesis, so they do not spend machine time.
   Their cells are still assessed and reported.
2. **A cell's sample is its valid runs' values for that metric**, the same
   values the analysis uses. A cell is never extended past 40 *runs*
   (record files, valid or not), whatever its value count.
3. **Constant cells have converged.** If every value is identical and there
   are at least 10, the cell needs no more runs.
4. **Censored cells continue until they have 10 values or 40 runs.** The
   minimum applies to values, because a test on fewer values is weaker no
   matter how many runs produced them. The share of runs with no value is
   reported alongside the result, not hidden in a smaller n.
5. **A statistic whose point estimate is exactly zero is left out of the
   decision**, and the cell's other statistics decide it. If all of them are
   zero, the cell has converged by the same reasoning as rule 3.
6. **Extra runs go in whole blocks, restricted to the cells that need them
   plus their comparison partners.** When a confirmatory criterion's cell
   must continue in a scenario, both its treatment and its reference cell in
   that scenario get the next block, so the comparison still meets the same
   drift. Each round is one more block: two runs per selected cell, in the
   order and with the arrival seed `expand_plan` already derives for that
   block index, so the base campaign's runs are exactly the first five
   blocks of the extended plan.
7. **Each round is decided once and written down before it starts**
   (`_campaign/adaptive-rounds.json`). A reboot finishes the recorded round
   before the next decision, so a power cut cannot change which runs happen.
8. **The analysis reads base and extension records together.** Every
   extension record carries its block index and environment manifest, and
   any round with a changed environment is reported.

## Consequences

- The extension is decided by code and pre-declared numbers, not by
  someone reading results between rounds. That is the property
  pre-registration needs, and why the driver runs on the measurement
  machine rather than waiting for an operator.
- Extending only some cells leaves the other arms at 10 runs, with their
  last run days earlier. Rule 6 keeps every extended comparison balanced,
  but a comparison between an extended and an unextended arm that no
  criterion names is not protected, and the write-up must say which cells
  were extended.
- Rule 4 can spend the whole cap on one arm that rarely reacts. That is
  the cost of not treating a censored observation as a measurement, and
  the censoring share is itself a finding for H2.
- At about 33 minutes per run, one round of the cells selected on
  02/10/2026 takes roughly half a day, and the worst case to the cap is a
  few days.

## Reversal trigger

Revisit if a round's environment manifest differs from the base campaign's
in anything that affects timing (kernel, CPU governor or turbo, k3s or
platform versions), in which case the extended cells may no longer be
comparable with the unextended ones. Revisit rule 4 if a censored cell
reaches 40 runs with fewer than 10 values: a survival-style comparison would
then be the honest analysis, not a count that never arrives.
