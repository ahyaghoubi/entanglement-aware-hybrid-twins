# ADR-0037: After the campaign 3 controller pilot, keep floors the arrivals need and lengthen the quiet phase

Date: 03/11/2026 · Status: accepted (provisional); amends [ADR-0036](ADR-0036-campaign-3-sustained-overload.md) Decision 1 before plan v4 is registered

## Context

The controller pilot that ADR-0036 Decision 5 required ran on the measurement
machine on 03/11/2026, 13:17 to 14:55 CET: `ours-rule` alone, two runs of
`smart-city-1n-sustained-overload` (`~/work/c3-pilot-runs/`). Only
`mode_changes` and the EAC log were read, as the plan says. It **passed the
gate**: both runs switched `ngsi-ld-city-parkingspot` to microservice, at
930 s and 928 s into the window, both by the steady-load rule (arrivals
29.4/s above 14.7/s for 600 s), with no failed action.

It also showed two controller behaviours that campaign 3 would otherwise
measure as if they were the design:

1. **Floor flapping in microservice mode.** Each run raised the replica
   floor (timeliness about 0.37), released it after the 120 s release dwell,
   and raised it again on the next breach: three cycles per run, all inside
   the overload. `_rule_release_floor` releases a floor once the interface is
   "comfortable" (queue at most 50, ODTE at least target plus headroom), but
   it is comfortable *because* the raised floor is serving the load. The
   rule already kept a floor the forecast still needs; it did not look at
   the arrivals actually observed.
2. **The revert at the edge of the window.** Run b1 reverted at 2648 s of
   2700 s; run b0 did not revert inside the window. "Comfortable" needs ODTE
   at least 0.95 + 0.05 = 1.0, so one late event resets the 600 s revert
   dwell. In b0 an ODTE sample of 0.992 near 2115 s put the revert at about
   2720 s. With a 900 s quiet phase, whether a revert is observed depends on
   chance.

## Decision

1. **A floor the observed arrivals still need is not released.**
   `_rule_release_floor` returns nothing while
   `ceil(arrival_rate / capacity_hz)` exceeds the floor it would release to,
   for the microservice replica floor and the serverless warm floor alike.
   This mirrors the forecast guard already in the rule. Without a
   `capacity_hz` the rule is unchanged.
2. **The quiet phase is 1500 s, not 900 s**, so the scenario lasts 3300 s.
   That covers the comfort onset seen in the pilot (about 250 to 320 s after
   the overload), the 600 s dwell, one dwell restart, and the cutover.
   The rates and the overload phase are unchanged.
3. **The revert headroom (`revert_odte_headroom` 0.05) is not changed.**
   Lowering it would be tuning on pilot data. The revert stays exploratory
   in plan v4, and the thesis reports that "comfortable" requires a perfect
   ODTE sample.
4. **The pilot is re-run** on the changed code before v4 is registered, with
   the same gate and the same rule about what may be read.

## Consequences

- Campaign 3 measures a controller whose replica floor holds through the
  overload. KEDA still scales above the floor; only the controller's own
  release is held.
- Each run is 600 s longer: about 70 hours for 60 runs instead of 60.
- Both changes come from a pilot that read the controller's actions, not
  outcome metrics, and neither changes a margin or a rate. They are still
  post hoc changes to the system under test and the scenario, made after
  campaign 2's verdicts were read, and are disclosed as such.
- The 1.0 comfort threshold stays a known property of the controller. A
  run with no revert is reported as such, not excluded.

## Reversal trigger

- The re-run pilot shows a switch missing in either run, or flapping that
  continues in microservice mode during the overload: diagnose before
  registering, as ADR-0036 requires.
- The re-run pilot shows the floor never released in the quiet phase:
  the arrival-rate guard is wrong (for example, a stale arrival rate), and
  is fixed before registration.
- The supervisor judges the 1.0 comfort threshold a defect rather than a
  property: fixing it is a new ADR and a new pilot, before registration
  only.
