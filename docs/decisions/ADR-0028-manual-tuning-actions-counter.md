# ADR-0028: Correcting the `manual_tuning_actions` counter after the campaign

Date: 04/10/2026 · Status: accepted (provisional), after the seed-29092026 campaign and after its verdicts were read

## Context

H3's confirmatory criterion `H3-zero-manual-tuning-actions` requires
`manual_tuning_actions` to be 0 for `ours-rule`. It was registered on
12/09/2026 ([pre-registration.md](../pre-registration.md)), before any
measurement. The counter
(`harness/live.py`, commit `a3a80c1`, the same day) counts the Twin Interfaces
in an arm's overlay patch that carry an `autoScaling` block. The same commit
recorded what it should give in `pre-registration.md`: **0 for `ours-rule`
and `ktwin-vanilla`, 6 for each fixed-replica arm**. At that time only the
fixed-replica arms' patches had a block, so counting blocks gave exactly that.

On 24/09/2026, four days before the campaign, commit `0f2c218` made every
arm's patch carry a block that resets the bounds to the upstream default
(`minScale: null`, `maxScale: 20`), because a merge patch keeps omitted
fields, and a fixed-replica arm would otherwise leave its bounds on the next
arm in the block order. The counter was not changed with it. From then on it
counted the reset as a decision, and every arm in the campaign recorded 6.
The verdict therefore read **FAIL, 0 of 30 runs** for a property that the
deployment does have.

**How this was found matters.** It was found on 04/10/2026 because the
verdict looked wrong, after the session that found it had read every
verdict. Correcting a metric after seeing its result is what
pre-registration exists to prevent, so this ADR states the conditions under
which the correction is still defensible, and keeps the original verdict
reproducible.

## Decision

1. **The counter counts an interface only if its `autoScaling` block sets a
   bound other than the upstream default** (`analysis/tuning.py`,
   `count_hand_chosen_bounds`). A block that only restores the default is a
   reset, not a decision. A pinned floor, a pinned count or a changed ceiling
   each count as one decision. `harness/live.py` uses the same function, so
   future runs record the corrected value.
2. **The rule is fixed by what was registered, not chosen against the
   data.** It reproduces the registered expectation for every arm, not only
   the arm the criterion names: 0 for `ours-rule`, `ours-predictive`,
   `ktwin-vanilla`, `keda-reactive-strongest` and
   `published-forecast-reference`; 6 for `over-provisioned`,
   `under-provisioned` and `all-microservice`. A test checks those counts
   against the generated overlay files, so a future generator change that the
   rule does not follow fails a test instead of a verdict.
3. **Run records are never edited.** The analysis recounts at load time
   (`analysis.tuning.correct_records`), only for records whose provenance
   carries the old counter's wording, and only if the overlay file named in
   that provenance still gives the old count the record holds. Otherwise the
   value stays as recorded and the verdict says why. The overlay files have
   not changed since `bbf0243`, the commit the campaign started from.
4. **Both verdicts are reported.** `verdicts.md` lists every correction
   (system, runs, recorded, corrected, file). `python3 -m analysis
   --no-corrections` reproduces the verdict as the campaign's own code
   computed it. The results chapter reports both, as
   [pre-registration.md](../pre-registration.md#deviations) requires.
5. **The plan file is not versioned for this.** The criterion, its metric,
   its threshold and its registered expected values are unchanged. What
   changed is the code computing the metric, which is now brought back into
   line with the registration. The deviation is recorded in
   pre-registration.md all the same.

## Consequences

- `H3-zero-manual-tuning-actions` becomes **PASS, 30 of 30** under the
  correction and stays **FAIL, 0 of 30** without it. The confirmatory tally
  becomes 3 pass, 6 fail. No other criterion uses this metric.
- The comparison table's `manual_tuning_actions` rows change accordingly.
  All 350 records were corrected and none was refused.
- **Debugging asymmetry.** This bug was found because a verdict failed. A
  bug that makes a criterion pass is less likely to be noticed the same way.
  The two passing confirmatory criteria (`H1-latency-p95-non-inferiority`,
  `H2-zero-manual-interventions`) need the same scrutiny before the
  write-up, and the write-up should say whether they got it.
- The bug has the same shape as most bugs in
  [bring-up-log.md](../bring-up-log.md): a change made for one reason (no
  bounds leaking between arms) silently changed the meaning of something
  written for another reason (the H3 counter), and nothing connected them.
  The new overlay test is that connection.

## Reversal trigger

Revisit if the overlay generator changes what a reset block looks like, or
if any arm's registered expected count stops matching the counter (the
overlay test fails). Revisit the whole correction if the supervisor or an
examiner judges that a post-hoc metric correction cannot be reported as
confirmatory evidence even with the registered expected values. In that case
H3's confirmatory verdict is the uncorrected FAIL, labelled as a measurement
defect, and the corrected value is reported as exploratory.
