# ADR-0036: Campaign 3, a sustained-overload scenario that reaches the controller's own trigger

Date: 03/11/2026 · Status: accepted (provisional); written after campaign 2's verdicts were read, before any campaign 3 measurement; Decision 1's quiet phase amended to 1500 s by [ADR-0037](ADR-0037-pilot-findings-release-guard-and-quiet-phase.md)

## Context

Campaign 2 finished on 03/11/2026 with 314 of 314 valid runs and passing
manipulation checks ([bring-up-log.md](../bring-up-log.md), 03/11/2026).
Its verdicts cannot speak to the controller, because the controller never
switched an execution mode in any `ours-rule` or `ours-predictive` run. Both
arms ran as serverless KTWIN with a monitor attached, and every pass is a
property of serverless KTWIN.

The reason is in the policy, not a defect. Since
[ADR-0034](ADR-0034-warm-floor-and-when-to-switch.md), a serverless twin
switches to microservice only for steady load: parking-spot arrivals above
one replica's `capacity_hz` (14.7/s) for `steady_load_seconds` (600 s), or
a sustained breach with the warm floor at its ceiling. Campaign 2's longest
overload was a 90 s burst hold, and serverless KTWIN kept ODTE close enough
to target that the warm floor never reached its ceiling. No campaign 2
scenario could trigger a switch.

The run records also did not carry the controller's actions. "The
controller never switched" rests on each record's window-start and
window-end execution modes and on the six hours of `eac_actions_total`
Prometheus retained. A switch and revert inside one window would have been
invisible.

**This scenario is designed after the campaign 2 verdicts were read.** That
is the main threat to it, and it is stated here and in the plan rather than
left for a reader to infer.

## Decision

1. **One new scenario, `smart-city-1n-sustained-overload`** (2700 s,
   staircase on the parking spot's own rate): 300 s at 5.9/s, 1500 s at
   29.4/s, 900 s at 5.9/s. Both rates are campaign 2's calibrated levels
   (0.4 and 2 times one replica's capacity, from the 05/10/2026 pilot), so
   nothing is re-tuned. The overload outlasts the switch trigger (600 s)
   plus a cutover (about 132 s observed) by several hundred seconds, so
   the microservice form serves load inside the window. The quiet phase
   outlasts the revert dwell (600 s). A test pins these relations to the
   policy's own timers.
2. **Three arms, 20 runs each, complete ABBA blocks, no adaptive rounds**
   (`run-matrix-campaign3.json`, 60 runs): `ours-rule` (primary),
   `ktwin-vanilla` (its reference: the same platform, never switching) and
   `all-microservice` (exploratory). n is campaign 2's burst-scenario n,
   which ADR-0031 took from within-cell variance, not from effect sizes.
3. **Plan v4** (`pre-registration-v4.json`), with one manipulation check
   gating every confirmatory criterion: each valid `ours-rule` run must
   show at least one switch to microservice. If any does not, the dependent
   criteria are **not testable**, never pass or fail. The confirmatory
   criteria, all `ours-rule` against `ktwin-vanilla`:
   - **H5, superiority:** lower twin CPU per event (A12 threshold 0.64);
   - **H1, non-inferiority:** end-to-end p95 within 1.5 times, completion
     within 1.05 times;
   - **H4, non-inferiority:** ODTE-at-target fraction no worse by more than
     0.02.

   **No margin or threshold is new.** Each is one v3 already registered for
   the same kind of contrast, and a test enforces this. H4 here is
   deliberately non-inferiority: campaign 2 failed H4's superiority claim,
   and a scenario chosen afterwards may not be used to win it back.
4. **The harness records what the EAC did**: switches each way and
   microservice time from the EAC's commanded-mode gauge
   (`eac_execution_mode`), and actions by kind from `eac_actions_total`,
   over the run window. An arm without an EAC has no such metric, never 0.
5. **A controller pilot before registration**: `ours-rule` alone, two runs
   of the new scenario, with `campaign.pilot --rehearsal`. Only the
   controller's actions are read from it (did it switch, when, did it
   revert). No outcome metric is read, and no reference arm runs, so
   nothing can be compared or tuned. Plan v4 is registered at its own
   commit only if the pilot shows a switch in both runs.
6. Campaigns 1, 2 and 3 are never pooled. Campaign 2's verdicts stand as
   registered.

## Consequences

- About 60 hours of machine time at campaign 2's overhead per run (about 70 since ADR-0037 lengthened the quiet phase).
- If the controller switches, campaign 3 answers the question campaign 2
  could not: does the switch, when it happens, pay against the platform
  that never switches? A pass shows a property of the controller in one
  regime the author chose after seeing data, not a general result, and the
  thesis must say so.
- If the pilot shows no switch, the scenario is not run as designed. The
  cause is then a controller or observable defect to diagnose, not a reason
  to raise the load until something happens.
- The expected H5 direction leans on campaign 2's observation that
  all-microservice was cheaper per event than serverless in the burst
  scenario. That observation came from a scenario where all-microservice
  queued heavily, so it is weak support, and the criterion may well fail.
- `ours-predictive` is not in campaign 3. ADR-0011 makes the rule policy
  the contribution, and the forecaster cannot change a switch decision
  (ADR-0034: a forecast no longer switches).

## Reversal trigger

- The pilot shows no switch to microservice in either run, or a switch so
  late that the microservice form serves less than 300 s of the overload:
  the scenario is withdrawn, and the controller or the observable is
  diagnosed first.
- The pilot shows the overload rate saturating the switched form so badly
  that no run could complete (for example, a backlog that does not drain in
  the quiet phase): the rate is wrong for this question, and changing it is
  recorded as a new decision before registration, never after.
- The supervisor rules a post hoc scenario out of the thesis's confirmatory
  claims: plan v4 becomes wholly exploratory, recorded as a superseding ADR.
