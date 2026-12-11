# ADR-0026: Hold one replica while a Twin Interface switches into microservice mode

Date: 27/09/2026 · Status: accepted (provisional), before comparative measurements

## Context

The blue-green mode switch
([ADR-0004](ADR-0004-controller-and-hybrid-switching.md), operator patch `0003`) cuts
over to the microservice form only once its Deployment has a ready replica.
Until then the serverless form keeps serving. A scaling policy whose floor is
0 lets KEDA hold that new Deployment at zero replicas whenever its queue is
idle. The project's working notes had recorded this since 12/09/2026 as "likely a non-issue",
on the reasoning that a switch is normally requested because of load.

That reasoning holds for a switch the EAC requests during a run. It does not
hold for the campaign's own arm changes. `apply.sh` sets each arm between
runs, before any load starts, once the previous run's queues have drained
(and the pre-run queue gate,
[ADR-0023](ADR-0023-queue-backlog-between-and-within-runs.md), empties
anything left right after), so the queues are idle by design. On the measurement
machine's smoke campaign (27/09/2026), `keda-reactive-strongest` (the
drain-time policy, floor 0) switched all six interfaces to microservice.
One of them, `ngsi-ld-city-device`, had a Deployment already at zero
replicas from an earlier attempt, and it never cut over. The harness's
3-minute reconcile check failed, and the recovery service retried the same
arm every 10 minutes for 7 hours. The other five got through only because a
missing Secret had broken KEDA as well, which left them at the one replica
they were created with. With KEDA working they would have waited as well.

## Decision

While a switch into microservice mode is in progress (the observed mode is
set and is not microservice), the operator renders the ScaledObject with its
floor raised to at least 1, and its ceiling to at least the floor, since
KEDA rejects a floor above the ceiling (`cutoverReplicaFloor`). Once cutover
completes, the next reconcile renders the policy's own bounds. They differ
from the recorded last-rendered bounds, so the operator re-asserts them
(operator patch `0004`'s rule), and KEDA may scale to zero again from then
on. A floor already at or above 1 is left alone. Creating an interface
directly in microservice mode is not a switch, so its floor is not raised.

The alternatives were rejected:

- **Cut over at zero replicas.** That would route traffic to a form with no
  pod, which is the failure mode blue-green exists to prevent.
- **Warm each arm with traffic before the switch.** The pre-run queue gate
  deliberately empties the queues, and warming them would put unmeasured
  load into a measured arm's history.
- **Give the drain-time arm a floor of 1.** That changes the arm itself:
  KEDA's strongest reactive policy includes scaling to zero, and the
  baseline must be that policy as KEDA ships it
  ([evaluation.md](../evaluation.md) Baselines #5).

## Consequences

- An arm switch with an idle queue completes. That is every arm switch in
  the campaign.
- During the dual-run window the new form runs one pod it might otherwise
  not. The window precedes the run, and the cost is not measured.
- The EAC can raise a microservice interface's floor only after cutover. A
  `SetReplicas` action is gated to microservice mode already
  (bring-up-log, 11/09/2026), so nothing changes there.
- Envtest covers the raised floor, the cutover, and the restored floor
  (`twininterface_replicabounds_test.go`), and the test fails without the
  fix. Live, the stuck interface cut over within seconds of the new
  operator starting.

## Reversal trigger

Revisit if any of these happens:
- a run record shows an interface's replica count held at 1 after cutover
  in a floor-0 arm. The restore would then have failed, and the arm would no
  longer be the policy it claims to be;
- KEDA gains a native way to hold a floor during a rollout, which would make
  this operator-side rule redundant;
- the campaign starts switching modes under load rather than between runs,
  so that the idle-queue case no longer arises.
