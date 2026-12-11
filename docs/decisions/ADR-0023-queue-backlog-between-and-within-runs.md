# ADR-0023: Queue backlog between runs and within them

Date: 26/09/2026 · Status: accepted (provisional), before comparative measurements

## Context

The first steady-ramp rehearsal run on the Linux measurement machine
(`smart-city-1n-steady-ramp__ours-rule__rep001`, 26/09/2026) had both load
generators exit cleanly. It was still invalidated by
`queue_depth_bounds: peak queue depth 8419.0 (bound 1000.0)`. Broken down by
queue from Prometheus, nearly all of it sat in one queue:
`ktwin.ngsi-ld-city-offstreetparking`. It peaked at 8,961, still held 7,938
when the window closed, and was draining at roughly 3.5 messages a second.
The ingress queue (`mqtt-dispatcher-queue`) stayed empty. In a dropout run
the same queue peaked at 208 and emptied.

The off-street-parking service was healthy (about 35-40 ms per event, no
errors). The limit is delivery. Every twin-interface Trigger uses
eventing-rabbitmq's default parallelism of 1, i.e. one message at a time; only
`event-store-trigger` sets one (1000, set upstream). Steady-ramp's parking
spot traffic (5 to 40 Hz) fans out to off-street parking faster than serial
delivery drains it.

Three separate problems follow:

1. **Carry-over.** The next run in the ABBA order, a different arm, started on
   that backlog. One arm's leftover load was measured as another's. The
   harness already refused to start on an old backlog, but only for the MQTT
   ingress queue.
2. **Is serial delivery the system or the testbed?** Off-street parking is not
   one of the three measured interfaces, yet its backlog dominated the total.
3. **The depth monitor judged the outcome.** `queue_depth_bounds` summed every
   queue in the vhost, so it invalidated a run for the system under test's own
   backlog. A validity gate conditioned on the outcome excludes exactly the
   runs in which an arm delivered badly, which biases every comparison towards
   good performance. That is the same flaw fixed for the queue-only
   arrival-rate gate the same day (bring-up-log.md). The monitor is
   pre-registered by reference: the pre-registration excludes a run if and only
   if a fidelity monitor marks it invalid, and
   [evaluation.md](../evaluation.md#method--rigour) lists "queue-depth bounds"
   among them.

## Decision

1. **Drain, then purge, before every real run.** After the arm is applied and
   before load starts, the harness (`run._drain_queues_before_run`) waits up to
   `--drain-timeout` seconds (default 600) for every queue in the vhost to hold
   nothing ready or unacknowledged, polling every 15 s. Whatever is still
   ready then is purged. Unacknowledged messages cannot be purged, since a
   consumer holds them, so they are recorded. Everything the gate saw and did
   is written into that run's record under `fidelity.pre_run_queue_gate`: the
   initial backlog, time waited, messages purged per queue, and unacknowledged
   messages at start. A purge is never silent. It happens between runs,
   outside every measurement window. If RabbitMQ cannot be listed or a purge
   fails, the campaign stops rather than starting a run on unknown state.
2. **Keep upstream KTWIN's Trigger parallelism.** Serial delivery is how KTWIN
   as published delivers, and it applies to every arm. Raising it would make
   the thesis measure a modified KTWIN and would need its own justification.
   How an arm copes with this, including the backlog it builds in queues
   nobody measures, is part of what the comparison shows.
3. **Bound only the ingress queue (amendment to a pre-registered monitor,
   made before any comparative data).** `queue_depth_bounds` now reads
   `ingress_queue_depth_samples`: the depth of `mqtt-dispatcher-queue` alone,
   the queue the MQTT plugin fills and the MQTT dispatcher drains. A backlog
   there means the testbed is not taking in the load it offers, which makes
   the run unrepresentative whatever the arm. The HTTP path has no ingress
   queue, and its ingestion failures already invalidate runs through k6's
   `http_req_failed`. The bound (1000) is unchanged. Total depth across every
   queue is still recorded as `queue_depth_samples`, as data about the system
   under test, and no longer gates validity. The comparison tables and verdicts
   do not use it. The monitor keeps its name, so existing records and analysis
   code stay readable.

## Consequences

- No run starts on another arm's leftover load. A heavy steady-ramp run may
  cost up to 10 minutes of waiting before the next one. At the rehearsal's
  drain rate a backlog like run 5's is not cleared in that time and is purged.
  The campaign therefore also records how often purges happen, and how large
  they are, per arm. That is evidence in its own right about which arms fall
  behind.
- A purge discards events the system had accepted but not yet delivered. Twin
  state and the event store therefore miss those events. Nothing measured
  depends on them, because every run's metrics come from its own window.
- Runs in which an arm builds a large backlog in its own queues now stay valid
  and are compared. Before this, they would have been excluded, which would
  have hidden exactly the behaviour a hybrid execution model is meant to
  improve.
- This amends a pre-registered exclusion criterion. The amendment is dated,
  justified here, and made before any comparative data existed. Only
  rehearsal runs exist, and none of them is reported. The same standard as
  ADR-0020's version-2 amendment applies: the change must be declared in the
  thesis, not only in the repository.

## Reversal trigger

Revisit if any of these happens:
- purges happen before most runs of some arm, since the between-run wait would
  then be shaping that arm's starting conditions. In that case, lengthen the
  wait or reconsider the scenario's rate;
- the MQTT dispatcher turns out to be a per-arm component (it is not today;
  every arm shares it), because then its queue would no longer be
  arm-independent ingress;
- a published KTWIN configuration turns out to set Trigger parallelism, in
  which case decision 2 should follow it.
