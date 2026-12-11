# ADR-0032: Synthetic work on CPU time, and the arms' scaling signals

Date: 05/10/2026 · Status: accepted (provisional), after the first capacity pilot, before any campaign 2 measurement and before plan v3 is registered

## Context

The first capacity pilot ran on 05/10/2026 (06:05 to 07:30 CEST, one ABBA
block over `under-provisioned`, `over-provisioned` and `ktwin-vanilla`). It
is calibration, never a result, and the numbers below are quoted only to
explain why the instrument was wrong. An audit of arm fairness, made from the
code the same day, predicted the first finding before the pilot data was
read.

1. **The synthetic work cost less CPU the busier the pod was.**
   `pkg/server.Spin` looped on wall-clock time. Under a CPU limit, wall
   time keeps passing while the pod is throttled, and concurrent requests
   share the CPU while each one's clock runs. One 250m replica, at its CPU
   limit from the 30/s step, still completed 60 events/s: about 4 ms of
   CPU per event, not the 15 ms `work_ms` asked for. Eight replicas at
   90/s spent about 11 ms per event. So the under-provisioned knee was not
   one replica's capacity, and cost per event would have flattered
   whichever arm was most overloaded.
2. **Related events paid the work too.** The operator routes a related
   interface's events into a twin's queue for aggregation (parking spot
   events reach `ngsi-ld-city-offstreetparking`). The work was spun before
   the handler, so offstreetparking spun `work_ms` on every parking spot
   event it then skipped. Its queue backed up at 90/s in every arm (about
   2800 to 3800 messages), a shared bottleneck that belonged to no arm.
3. **The microservice form's queue-length signal was blind to in-flight
   work.** Read from KEDA v2.20.1's `pkg/scalers/rabbitmq_scaler.go`: over
   AMQP the scaler takes the passive `queue.declare` count, which is ready
   messages only. Over the management API, without
   `excludeUnacknowledged`, it counts ready plus unacknowledged. At Trigger
   parallelism 100 the dispatcher holds up to 100 unacknowledged events per
   queue, so a saturated replica could read as an empty queue.
4. **The drain-time baseline's target was a campaign 1 leftover.** It was
   60 s, matched to the old EAC drain-time threshold. Campaign 2's EAC acts
   on timeliness at T_d (1 to 2 s), so the baseline tolerated an expected
   drain thirty times its deadline before scaling out.
5. **Microservice forms could drop to zero.** The ScaledObject floor was 0.
   The same KEDA source shows ExpectedQueueConsumptionTime reports inactive
   at light steady load (empty queue, deliveries flowing) and active again
   once deliveries stop, so the drain-time arm could flap between 0 and 1
   replicas on the 10 s cadence interfaces. A hybrid that switched to
   microservice could likewise lose its only replica and bring back the
   cold starts the switch exists to avoid.
6. **Keep-alive defeats per-connection balancing.** The microservice form
   is reached through a ClusterIP, which kube-proxy balances per connection,
   and the dispatcher reuses its connections. Pods added by a scale-out
   could receive little traffic. Knative balances per request. Not
   measured; it follows from how both components work.

## Decision

1. **Spin on the thread's CPU time** (`CLOCK_THREAD_CPUTIME_ID`, with the
   goroutine locked to its thread; `spin_linux.go` in the services patch).
   An event then costs `work_ms` of CPU whatever the concurrency or
   throttling. The fallback for other platforms is only for building and
   unit tests.
2. **Apply the work only to an event the service handles as its own**
   (`TwinEvent.Handled`). `work_ms` is read before the handler, because
   handlers rewrite the payload.
3. **One request per connection in the twin server**
   (`SetKeepAlivesEnabled(false)`). The same code runs in both forms, so the
   cost of a connection per event is equal across arms.
4. **The queue-length trigger reads the management API**, counting
   unacknowledged messages, with the same HTTP-form Secret the drain-time
   policy already used (operator patch `0008`). Its per-replica value comes
   from the new optional `spec.service.autoScaling.queueLengthTarget`
   (default 20), to be set after the re-run pilot to one replica's capacity
   times T_d: the backlog one replica drains within its deadline.
5. **The drain-time target is the interface's own T_d**
   (`odteTargets.desiredTimelinessSeconds`), with 60 s kept only as the
   fallback for an interface that declares no targets.
6. **The microservice form's floor is one replica** in the operator,
   whatever `minScale` says (it is shared with the serverless form, where 0
   means scale to zero). The EAC configuration's release floor follows
   (`min_replicas` 1 in `systems.py`). This is what ADR-0004 already means by
   microservice mode, always-on. The cutover floor of ADR-0026 becomes
   redundant but is kept.
7. **The capacity pilot is re-run** on the rebuilt images before μ1,
   `work_ms` or `capacity_hz` replaces a placeholder. The first pilot's
   knees are discarded as calibration of a defective instrument.

Not changed: KEDA's `cooldownPeriod`, which only governs scaling to zero and
no longer applies to a microservice form; the forecast trigger's
`targetValue` of 50, which the EAC's own pre-scaling floor dominates in
`ours-predictive` (disclosed as inert); the forecaster's
`/metrics/arrival-rate` serving one interface's rate (disclosed: only the
loaded interface is expected to switch). Every v2 margin, reference and the
primary arm are unchanged.

## Consequences

- One services image rebuild (all six twins) and one operator rebuild, plus
  the CRD, before the re-run pilot.
- `keda-reactive-strongest` becomes stronger on latency (T_d target, no
  flapping) and loses scale-to-zero, which it did not reliably have. H5's
  low-duty comparison is between serverless scale-to-zero and always-on
  forms, as designed; the keda arm's lost zero is disclosed.
- The first pilot's numbers explain this ADR and are quoted nowhere else.
- `pkg/graph` in the operator failed once in a full parallel `make test`
  run and passed 20 consecutive isolated runs; no patch touches it.
  Recorded as an intermittent upstream test, not as a 0008 effect.

## Reversal trigger

- The re-run pilot shows one replica's completion rate still rising past
  1000 / (`work_ms` + native cost) per CPU core of limit, or CPU per event
  still varying with load by more than its step-to-step noise: the
  CPU-time spin does not do what it says, and the work must be made
  different again before any run.
- A live check shows the management API's `messages` count lagging the
  queue by more than one polling interval (RabbitMQ refreshes its stats
  every 5 s by default): move the trigger back to AMQP and disclose the
  ready-only signal instead.
- Per-pod CPU after a KEDA scale-out shows the new pods idle with
  keep-alives off: the balancing cause is elsewhere; reverse decision 3.
