# ADR-0040: Campaign 4's scenario, a shared CPU budget for the twin services

Date: 07/11/2026 · Status: accepted (provisional); written after campaigns 2 and 3 were read, before any campaign 4 pilot

## Context

Campaigns 2 and 3 never overloaded serverless KTWIN: Knative could always
add pods. The analytic model and the audit
([campaign-4-findings.md](../campaign-4-findings.md) items 21, 41, 59, 64,
sections H and M) say the execution form can only matter when the twins
compete for a limited amount of CPU, as on an edge node provisioned for its
workload, and that the fair test is against a serverless form with the same
per-replica target ([ADR-0038](ADR-0038-one-utilisation-target-for-both-forms.md)).

The `ktwin` namespace also holds the whole platform: the RabbitMQ broker,
dispatchers, Scylla, Redis, the graph store, the collector and the event
store (itself a Knative Service), about 4.4 cores of requests on
07/11/2026. A namespace-wide ResourceQuota would mix the platform's demand
into the budget, and the event store's own scaling into the contrast.
Knative 1.22.1 can set `priorityClassName` on a Revision's pods behind the
`kubernetes.podspec-priorityclassname` feature flag (disabled by default;
verified in `pkg/apis/config/features.go` at knative-v1.22.1), and a
ResourceQuota can be scoped to one PriorityClass.

## Decision

1. **The budget counts twin pods only.** A PriorityClass `ktwin-twin`
   (value 0, `preemptionPolicy: Never`, not global default) is set on every
   Twin Interface's pods in both forms, through a new optional
   `spec.service.priorityClassName` the operator renders (operator patch
   0010); Knative's `kubernetes.podspec-priorityclassname` flag is enabled.
   The ResourceQuota is scoped with `scopeSelector` to that class, on
   `requests.cpu`. The platform stays outside the budget, identically in
   every arm.
2. **Two loaded twins**: `ngsi-ld-city-parkingspot` (as in campaign 3) and
   `ngsi-ld-city-device` (no event-store call per event, so the shared event
   store does not confound the contrast; streetlight would). Both carry the
   same synthetic work (`work_ms` 15) and CPU request = limit 250m. The
   device's capacity is measured by the calibration pilot (Decision 6).
3. **Profile** (3300 s, like campaign 3): each loaded twin at its campaign 3
   base rate (parking spot 5.9/s; device at the same fraction of its own
   capacity) for 300 s, then at twice its own one-replica capacity for
   1500 s, then base for 1500 s. The device steps up and down 30 s after the
   parking spot, so the second twin asks for pods while the first already
   holds them.
4. **The budget is set by rule, not tuned**: the CPU requests of every twin
   at its scenario peak sized by rho\* (`ceil(peak / (capacity x rho*))`
   replicas per loaded twin, one replica per other twin), each pod counted
   with its full request (250m, plus Knative's queue-proxy request for a
   serverless pod), plus one spare pod's request for a cutover's dual-run.
   An edge node provisioned for its workload at Knative's own target
   utilisation is the realistic reading. All arms run under the same quota.
5. **Arms**: `ours-rule`, `ktwin-vanilla`, `serverless-tuned` and
   `all-microservice`, the last sized by Decision 4's rule (so it fits the
   budget with the spare pod free), with one replica per unloaded twin in
   this scenario.
6. **Pilots, in order, never reading a hybrid outcome**:
   1. *Calibration*: the device's one-replica capacity, with fixed-replica
      arms, as campaign 2's capacity pilot did for the parking spot. Its
      result fixes the device's rates and the budget before anything else.
   2. *Reference stress pilot*: `ktwin-vanilla` only, two runs. Gate: on at
      least one loaded twin, the share of completions within T_d in the
      stress phase stays below the ODTE target (0.95) for at least 120 s in
      both runs, and quota saturation is observed. Exploratory only, once,
      also with Knative's default `scale-down-delay` (0).
   3. *Functional rehearsal* of `ours-rule` under the quota and on the
      negative-control scenario, reading only actions, reasons, cutover
      times and replica counts.
7. **One declared escalation** if the reference pilot fails its gate: drop
   the spare pod from the budget (Decision 4). If it still fails, campaign 4
   is not run, and the thesis reports that serverless KTWIN could not be
   stressed under a fair configuration on this testbed, with the pilot's
   gate as written here.
8. **Negative control**: campaign 3's sustained-overload scenario, no
   budget, `ours-rule` and `ktwin-vanilla`. Expected: no switch.

## Consequences

- Needs operator patch 0010 (priorityClassName passthrough), a Knative
  feature-flag change and a PriorityClass on the cluster (platform
  configuration; the author signs off before it is applied), the publisher
  generalised to more than one loaded interface, the scenario definitions,
  and the overlays' quota component rescoped.
- Knative's queue-proxy request is charged to the serverless form, which is
  what it costs; the microservice form has no sidecar.
- If Knative at the ADR-0038 target sizes close to rho\* without
  overshooting, serverless may cope within the budget and the gate fails.
  That outcome is a result, and it is reported.
- Designed after campaigns 2 and 3 were read; disclosed in plan v5.

## Reversal trigger

- The calibration shows the device's capacity cannot be measured cleanly
  (no knee, or a knee set by something other than its pods): choose the
  second loaded twin again, in a new ADR, before the reference pilot.
- Scoping the quota by PriorityClass does not hold the twins' requests
  (pods admitted beyond the budget, or platform pods counted): stop and
  revisit the budget mechanism before any pilot reads an outcome.
- The cutover cannot complete within the budget even with the spare pod:
  revisit Decision 4's spare, before registration only.
