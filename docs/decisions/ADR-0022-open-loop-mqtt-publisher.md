# ADR-0022: The MQTT load generator is open-loop

Date: 26/09/2026 · Status: accepted (provisional), before comparative measurements

## Context

The queue path's load comes from two persistent QoS 1 MQTT publishers
(`experiments/configs/mqtt-replay/smart_city.py` for the Smart City
scenarios, `replay.py` for trace replay). Both published synchronously:
every PUBLISH waited for its own PUBACK before the next one could go out.
Both also abort the run if the publisher falls more than `--max-lag-ms`
(100 ms) behind its own schedule.

Together those two properties make the generator **closed-loop**. How fast
the system under test acknowledges determines when the next message leaves,
so the offered rate depends on the thing being measured. That is coordinated
omission, the failure
[evaluation.md](../evaluation.md#method--rigour) already rules out for the
HTTP path by requiring k6's open-model arrival-rate executors. Under the lag
guard, one slow acknowledgement anywhere in a run delays every message
behind it and discards the whole run.

This had already happened three times:

- the Mac pilot aborted two dropout attempts at 121.1 ms and 571.6 ms of
  lag. It then passed with the guard loosened to 5 s, which is a workaround
  and not a fix ([workload-audit.md](../workload-audit.md));
- on the Linux measurement machine (26/09/2026), rehearsal run
  `smart-city-1n-device-dropout__ktwin-vanilla__rep001` aborted 760 s into
  its 900 s window with `schedule lag 253.6 ms exceeds 100.0 ms`. The
  generator was not starved: it used 0.19% of its four dedicated cores
  ([ADR-0021](ADR-0021-cpuset-isolation-mechanism.md)). The delay was
  somewhere between it and RabbitMQ. Two diagnostic runs of the same cell
  passed, so the failure is intermittent.

Neither the broker's logs nor the port-forward's showed which component was
slow. This decision does not depend on knowing.

## Decision

1. **Publish open-loop.** `replay.PipelinedPublisher` sends every message on
   schedule and returns at once. A reader thread matches PUBACKs to packet
   IDs as they arrive and records each one's latency. Both publishers use it.
2. **A message fails if and only if it is never acknowledged.** After the
   last publish the publisher waits `--ack-grace-seconds` (default 10 s)
   for outstanding PUBACKs. Every message still unacknowledged then counts
   in `pub_fail`, which is what the harness reads as `dropped_iterations`
   (so the pre-registered `dropped_iterations = 0` validity rule is
   unchanged in form). `pub_succ` now means *acknowledged*, not merely
   sent.
3. **The lag guard stays at 100 ms**, but it now measures only the
   generator's own lateness, i.e. its sleeps and its sends. That is what a
   generator-fidelity monitor is for. A socket whose send buffer is full
   still blocks the sender and can still trip it. That is genuine
   backpressure the generator cannot hide, and it still aborts.
4. **Hard failures still abort**: a lost connection, a PUBACK for a packet
   not in flight, or 65,535 messages awaiting acknowledgement (packet IDs
   would otherwise be reused ambiguously).
5. **PUBACK latency is reported** (`puback_latency_ms: p50/p99/max`,
   `max_in_flight`) in the generator's stdout, which the run record keeps.
   It is **not** a pre-registered metric, and nothing may cite it as one.
   It is the broker's acknowledgement time, not delivery to a twin.

## Consequences

- A slow acknowledgement is now a delayed PUBACK, measured, rather than a
  shifted schedule and a discarded run. Offered load follows the declared
  cadence whatever the system under test does. That brings the queue path in
  line with the HTTP path's open model.
- A system under test that stops acknowledging no longer throttles its own
  load. In-flight messages accumulate and are counted as failures at the
  end. A run that previously aborted early now runs its full window and is
  invalidated by `dropped_iterations` instead, which is a more honest record
  of the same event.
- The generator uses a second thread. Its CPU is still inside
  `generator.slice`, so the generator-versus-SUT monitor still covers it.
- Tests: `experiments/tests/test_mqtt_publisher.py` drives both publishers
  against a fake broker that delays, withholds or forges PUBACKs. The
  end-to-end regression runs the real `smart_city.py` with one acknowledgement
  held for 400 ms. The committed synchronous version fails it with
  `schedule lag 207.4 ms exceeds 100.0 ms`; the open-loop version passes.

## Reversal trigger

Revisit if any of these happens:
- runs start failing on `pub_fail` from acknowledgements that arrive after
  the 10 s grace period, which would mean the grace is too short for this
  broker under load rather than messages being lost;
- the generator's own schedule lag, now isolated from the system under test,
  still exceeds 100 ms in rehearsal, which would point at the host
  (scheduling, cpuset) rather than the transport;
- RabbitMQ's MQTT plugin turns out to bound in-flight QoS 1 messages per
  connection below what a burst scenario needs, in which case the window
  must be capped explicitly and its limit declared.
