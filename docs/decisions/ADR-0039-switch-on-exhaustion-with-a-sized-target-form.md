# ADR-0039: Switch only when serverless is exhausted, and size the target form before cutover

Date: 07/11/2026 · Status: accepted (provisional); supersedes [ADR-0034](ADR-0034-warm-floor-and-when-to-switch.md) Decision 2 (when to switch) and amends [ADR-0026](ADR-0026-cutover-replica-floor.md) (cutover floor) and [ADR-0037](ADR-0037-pilot-findings-release-guard-and-quiet-phase.md) Decision 1 (release guard); written after campaigns 2 and 3 were read

## Context

Campaign 3's controller switched on load level alone (ADR-0034: arrivals
above one replica's capacity for 600 s), whether or not the twin was
behind, and the switch made latency, ODTE and CPU per event worse. The
audit ([campaign-4-findings.md](../campaign-4-findings.md) items 3 to 7,
13, 26, 41, 46, 58) found why, in the controller and the cutover:

- the controller read only `messages_ready`, while the backlog sits in
  unacknowledged messages, so its backlog signals never fired;
- floors were sized and released at 100% utilisation, and flapped
  (`SetReplicas` 5 in 15 of 20 runs);
- `SwitchMode` changed only `executionMode`; the Trigger's subscriber moves
  at cutover, so the new form, at ADR-0026's floor of 1, received the full
  load in one step;
- an ODTE-breach switch as coded would wait for the warm floor to climb to
  its ceiling, about 10 minutes, and ODTE (300 s window) gives no early
  warning;
- the controller's writes carry no field manager, and its action counters
  miss the first action of each kind.

The analytic model (findings section H) says the execution form helps only
when serverless cannot be given the pods it needs. The switch rule should
say exactly that.

## Decision

1. **Backlog signal**: the controller's queue length is ready plus
   unacknowledged messages, in every rule that reads it.
2. **Sizing**: every floor the controller sets is
   `ceil(arrivals / (capacity_hz x rho*))` with rho\* from
   [ADR-0038](ADR-0038-one-utilisation-target-for-both-forms.md); the
   ADR-0037 release guard keeps a floor while that value exceeds the floor
   it would release to.
3. **When to switch to microservice**: only when **serverless is observed
   exhausted** and the twin is **behind**, both sustained for two
   consecutive control periods (at least 120 s):
   - exhausted: the serverless form's ready pods are at `maxScale`, or twin
     pods are pending or unschedulable, or the namespace quota has rejected
     a twin pod in the period;
   - behind: control timeliness (60 s window) below target minus the
     hysteresis band, or the backlog rising.
   The steady-load trigger and the "warm floor at its ceiling" condition of
   ADR-0034 are removed. The latency-critical trigger is unchanged and
   unused in campaign 4.
4. **The target form is sized before cutover, in both directions**:
   `SwitchMode` carries a replica floor (Decision 2's value). The operator
   (patch 0009) renders it as the microservice form's `minReplicaCount`, or
   the serverless form's `min-scale`, and gates cutover on that many ready
   replicas instead of ADR-0026's one. A cutover timeout falls back to the
   old form and is logged.
5. **Revert to serverless** as before (comfortable plus the 600 s dwell),
   with comfort read from Decision 1's backlog signal; the new serverless
   form is sized by Decision 4.
6. **Instrumentation**: every controller write uses `fieldManager=eac`;
   every action counter series is initialised at zero at start-up; every
   action is logged with its time, kind, interface, reason and the values
   that triggered it.
7. **Not changed**: cooldowns, the revert dwell and headroom, the warm-floor
   action, the predictive arm's rules (the predictive arm is not in campaign
   4).

## Consequences

- In a scenario where serverless copes, the controller should not switch at
  all. Campaign 3's scenario becomes campaign 4's negative control.
- The switch needs the operator's patch 0009 (cutover floor and timeout) and
  the controller needs read access to the serverless form's pod counts and
  quota events (Prometheus, kube-state-metrics).
- **Follow-up, same day**: a timed-out cutover leaves `spec.executionMode`
  at the target while the old form serves. The EAC now reads back
  `spec.executionMode`, `status.observedExecutionMode` and the operator's
  `Cutover`/`CutoverTimeout` condition every pass (needs `get` on
  twininterfaces), plans for the form actually serving, and after a timeout
  issues one SwitchMode back to the serving form so the spec matches and
  the switch cooldown starts.
- The dispatcher still restarts at every switch (findings item 12): it is
  measured and disclosed, not fixed.
- Designed after campaigns 2 and 3 were read; disclosed in plan v5 and the
  thesis.

## Reversal trigger

- The functional rehearsal shows a switch whose logged reason is not
  exhaustion plus a breach, or a cutover that never reaches its floor: fix
  before registration.
- The negative-control rehearsal switches: the exhaustion test is wrong and
  is fixed before registration.
- Under the capped scenario the target form's floor cannot fit in the
  quota, so cutover always times out: the scenario's budget or the floor
  rule is revisited in a new ADR, before registration only.
