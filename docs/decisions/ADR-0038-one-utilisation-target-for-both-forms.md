# ADR-0038: One utilisation target sizes both execution forms in campaign 4

Date: 07/11/2026 · Status: accepted (provisional); for campaign 4, written after campaigns 2 and 3 were read

## Context

Campaign 3 compared forms that were sized by unrelated rules
([campaign-4-findings.md](../campaign-4-findings.md) items 1, 4, 15, 19,
39, 42):

- The serverless form used Knative concurrency target 1, inherited from the
  upstream Smart City demo specification (`ktwin-smart-cities-dtd` at
  dd4d55b, all six interfaces). The KTWIN paper's own experiments used 5;
  Knative's default soft target is 100 with 70% target utilisation.
- The microservice form's KEDA queue target was capacity x T_d (29
  messages, ADR-0032), which lets a replica's backlog grow to T_d of work
  before scaling: about 100% utilisation by construction.
- The controller sized replica floors as `ceil(arrivals / capacity)`, also
  100% utilisation, and released floors to that level mid-overload.
- `all-microservice` was pinned at 2 replicas, exactly one replica's
  capacity times two at 29.4/s.

The analytic model (findings section H) shows that at steady load the two
forms differ only through these settings. A comparison in which they differ
is a comparison of settings, not of execution forms.

## Decision

1. **One utilisation target, rho\* = 0.70**, Knative's own default target
   utilisation. It is not derived from any campaign result.
2. **One per-replica in-flight target, x\* = 2** for every scaling signal:
   rho\*/(1 - rho\*) = 2.33 requests in the system per replica at rho\*
   (processor sharing), rounded down so that neither form is sized leaner
   than the rule. Applied as:
   - Knative concurrency `target: 2` on every interface in every serverless
     form (overlays patch `spec.service.autoScaling.target`), replacing the
     upstream 1. `maxScale` stays 20.
   - KEDA `queueLengthTarget: 2` for every microservice form, counting ready
     plus unacknowledged messages (ADR-0032's counting is kept). This
     replaces capacity x T_d.
3. **Controller floors** are `ceil(arrivals / (capacity_hz x rho*))`,
   everywhere the controller sizes replicas or warm floors (ADR-0039).
4. **Fixed-replica arms** are sized for the scenario's peak with the same
   rule: `ceil(peak arrivals / (capacity_hz x rho*))` per loaded interface.
   `all-microservice` at 29.4/s and 14.7/s per replica gets 3, not 2.
5. **A tuned-serverless arm** joins campaign 4 (findings item 59): the
   serverless form with target x\* and a static `min-scale` of
   `ceil(base arrivals / (capacity_hz x rho*))` per loaded interface, and
   no controller. It is the settings-only alternative to switching; if the
   switching hybrid cannot beat it, that is reported as RQ2's answer.
6. **Unchanged:** CPU request = limit (250m) on every loaded interface,
   Trigger parallelism 100, `scale-down-delay: 5m` (ADR-0030). The
   reference-only pilot is also run once with Knative's default delay (0),
   exploratory, so that no scenario depends on our own setting alone.
7. **Rejected:** a `MessageRate` KEDA trigger (needs an operator change and
   a second signal; one in-flight target for both forms is simpler to
   argue); keeping target 1 for "KTWIN as published" (it would make any
   capped-budget result a property of the demo's setting).

## Consequences

- `ktwin-vanilla` in campaign 4 is no longer the upstream demo
  configuration; the thesis says so, and campaigns 2 and 3 stay reported as
  run with target 1.
- With target 2, Knative should hold fewer pods than in campaign 3, which
  narrows any reserved-capacity advantage the hybrid might show. That is the
  point: the advantage left is the execution form's.
- Every value here was chosen after campaigns 2 and 3 were read. None is
  tuned on them: rho\* is Knative's default, x\* follows from it, and the
  capacity comes from the calibration pilot.

## Reversal trigger

- The calibration pilot shows a replica's capacity differs between the two
  forms at the same CPU limit: then capacity_hz is per form, and this ADR is
  amended before registration.
- The reference-only pilot shows Knative at target 2 never exceeds a few
  pods under the capped scenario: the scenario, not this rule, is revisited
  (ADR for campaign 4's scenario).
- The supervisor prefers the upstream target 1 for the reference arm: then
  both target 1 and target 2 serverless arms are registered, and the cost is
  stated.
