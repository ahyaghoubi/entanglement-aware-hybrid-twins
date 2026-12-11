# ADR-0034: A warm floor for the serverless form, and switching only where the microservice form pays

Date: 05/10/2026 · Status: accepted (provisional), after the functional rehearsal and before plan v3 is registered or any campaign 2 measurement

## Context

The functional rehearsal (campaign-2-plan.md §G, bring-up log 05/10/2026)
found no defect left in the controller, but it showed how the design meets
this platform. At campaign 2's rates the serverless form under Knative met
every deadline in the burst scenario, while the microservice form under KEDA
did not: KEDA added replicas 30 to 90 s into each burst. When
`ours-predictive` switched a twin to microservice ahead of a burst, the
burst that followed was its worst.

Three things in the design explain this, and none of them was read off a
result:

1. **The serverless form had no lever.** docs/design.md D2 promised "cold-start
   relief via `min-scale≥1` warm paths for hot/critical twins" and
   pre-warming. The EAC had three actions (`SwitchMode`, `SetPlacement`,
   `SetReplicas`, the last on the KEDA ScaledObject only), so a serverless
   twin's one response to a breach or a forecast burst was a switch to the
   other form.
2. **The switch lands late for a burst.** It fires after a 60 s sustained
   breach, then waits for the new pods; by then a burst that ramps in 60 s
   has peaked. And the form it lands on reacts more slowly by construction:
   Knative's autoscaler sees every request, KEDA polls the queue.
3. **The twins have no start-up cost to speak of.** The Smart City services
   are small Go programs. The only state they load is the twin graph, and
   they load it lazily, on the first event, so the readiness probe passes
   before a twin can work and the first event after a cold start pays the
   load.

## Decision

1. **`SetWarmFloor`, a fourth action.** It merge-patches the Twin
   Interface's `spec.service.autoScaling.minScale`, which the operator
   already renders as `autoscaling.knative.dev/min-scale` (patch 0003), so
   no operator change is needed. Knative's autoscaler still scales above the
   floor. Each form gets its own floor:
   - a platform-side breach raises the warm floor one step on a serverless
     twin (the replica floor on a microservice twin, as before), with the
     replica cool-down;
   - `ours-predictive` raises the warm floor to ceil(forecast / capacity_hz)
     ahead of the load, even to 1, since one warm instance is what keeps a
     scaled-to-zero twin out of a cold start. The burst guard suspends it,
     as it suspended pre-scaling;
   - the floor is released one step at a time once comfortable for the
     release dwell, down to 0 (1 for a latency-critical twin), unless the
     forecast still needs it.
2. **A serverless twin moves to microservice only where that form pays:**
   - a latency-critical twin, as before;
   - **steady load**: arrivals (the queue's publish rate) above one
     replica's `capacity_hz` continuously for `steady_load_seconds` = 600 s,
     equal to `revert_dwell_seconds`, because a switch is only worth its
     cutover for load that lasts at least as long as the soonest a revert
     could undo it. Without `capacity_hz`, the queue-depth threshold stands
     in. This replaces the old 60 s `load_sustained_seconds` trigger;
   - a sustained platform breach **with the warm floor already at its
     ceiling**, when the warm path has nothing left to give.

   A sustained breach alone no longer switches, and a forecast no longer
   switches at all. The forecaster's 120 s horizon cannot tell a long load
   from a burst, so the switch uses observed sustained arrivals in both
   arms.
3. **The services load the twin graph before they listen**
   (`ktwin-smart-cities-services-startup-load.patch`). The cold start then
   contains the real load and the readiness probe means "ready to work". **No
   delay is added.** A per-instance state load that the stateless handlers
   never use would be an invented cold start, which is exactly what the
   rehearsal rule and the report's list of forbidden changes rule out. No
   start-up cost from an independent source was found and verified, so none
   is used. A side benefit: the lazy load was unguarded, so concurrent
   first events could each load it; loading before listening removes that
   race.
4. **One exploratory criterion, `H4-odte-low-duty-vs-vanilla-v3`**:
   `ours-rule` against `ktwin-vanilla` on `smart-city-1n-low-duty`, the
   regime where scale-to-zero cold starts occur, at the confirmatory H4
   margin. It is not added to the confirmatory H4 criteria. Their
   intersection-union rule (ADR-0031) would make every listed scenario a
   further hurdle, and changing that rule is on campaign-2-plan.md's list
   of goalpost moves.

Unchanged: every margin, threshold, reference, the primary arm, the
scenarios' rates and timers, the confirmatory criteria, and every baseline
arm (none of them runs an EAC). Each arm's overlay already re-applies
`minScale: null` before every run, so a warm floor never survives into the
next run or arm.

## Consequences

- **The expected outcome barely moves, and the thesis says so.** In the
  burst scenario Knative already scores the maximum ODTE, so
  `ours-rule` can at best tie `ktwin-vanilla` on H4; no controller change
  beats a perfect score. A win is possible only where cold starts matter,
  and the graph load is likely small, so the low-duty criterion may tie too.
  That is reported, not tuned away.
- Raising `min-scale` changes the Knative revision template, so Knative
  rolls a new revision: it brings up `min-scale` pods, then moves traffic.
  The old revision serves until then. A rollout during a burst costs pods
  and may show in latency; the next rehearsal checks for it.
- `ours-rule` changes, not only `ours-predictive`: both now hold the
  serverless form under breach rather than switching. The rehearsal must be
  re-run on all three arms under the same rule before plan v3 is
  registered.
- `ours-predictive` in the low-duty scenario is not added. Its season is the
  burst scenario's spacing (ADR-0033), so it could not anticipate low-duty
  bursts without a second supplied season; that is the supervisor's call.
- The rehearsal records `eac_warm_floor`, and `eac_actions_total` by kind
  (the query grouped by a label the metric does not have, so every kind,
  `NoAction` included, was summed into one series).

## Reversal trigger

- The re-run rehearsal shows a warm-floor rollout during a burst making
  latency worse than holding the floor: then `SetWarmFloor` acts only from
  the forecast, ahead of the load, never reactively mid-burst.
- The measured graph load on the measurement machine is a large share of a
  cold start and a load failure keeps pods from ever becoming ready: add a
  bounded retry, never a fixed delay.
- An independent, citable start-up cost for a stateful digital twin is
  found: it may be used only with a twin that actually uses the loaded
  state, decided before any campaign 2 run, in a new ADR.
