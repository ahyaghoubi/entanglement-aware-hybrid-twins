# ADR-0029: Campaign 2 measures after the twin, under synthetic per-event work

Date: 04/10/2026 · Status: accepted (provisional), after campaign 1's verdicts were read, before any campaign 2 measurement

## Context

The review of campaign 1 ([campaign-2-plan.md](../campaign-2-plan.md),
[bring-up-log.md](../bring-up-log.md) 04/10/2026) found the campaign could
not tell its arms apart, for reasons in the instrument and the workload
rather than the systems under test:

- The ODTE Collector's Triggers subscribe to the raw `ktwin.real.*` events,
  **in parallel with** the twin services, so nothing a twin does reaches
  ODTE. [ADR-0009](ADR-0009-event-store-and-collector-path.md) chose the
  event stream over the event store to keep database latency out of the
  metric. That reasoning stands, but the stream it reads is upstream of the
  twin. The k6 latency stops at the broker ingress. Throughput is the offered
  rate.
- At the native services' cost (about 1 ms of CPU per event), the shared
  store saturates on this machine before any twin does. Every twin Trigger
  delivers one message at a time (parallelism 1). Under-provisioned (one
  replica) and over-provisioned (eight) scored the same on every metric.
- Reaction time was read from pod names, which also match the previous
  arm's terminating pods.

The author was asked three questions on 04/10/2026 and chose the
recommended answer to each.

## Decision

1. **Measure after the twin.** A patch to the Smart City services' shared
   server (`ktwin-smart-cities-services-completion-and-work.patch`, applied
   after the existing nil-graph patch) makes every twin emit
   `ktwin.completion.<interface>` once it has handled a real event. The
   event carries the producer's timestamp (the publisher's microsecond body
   `timestamp`, falling back to the CloudEvent `time`, which the
   mqtt-dispatcher truncates to the second) and the completion time. The
   Collector subscribes to completions. An observation is completion minus
   production, so it includes queueing, cold start and processing: the path
   ADR-0005 Decision 5 says the platform controls. Upstream demo code is
   patched, disclosed, in the same way as the earlier nil-pointer fix.
2. **Synthetic per-event work.** The same patch busy-spins for the event's
   `work_ms` (or `WORK_MS`) before handling it. A scenario sets the cost of
   an event, and so a replica's capacity μ1, and can change it mid-run (the
   work-doubling degradation) without redeploying anything. Realism is
   traded for discrimination, disclosed. With native costs no arm can
   differ on this machine.
3. **kube-state-metrics** joins the platform (a new component, approved). It
   lets reaction time count the desired replicas of the current arm's form,
   and lets cost attribute CPU to the twin path by pod labels.
4. **What stays the same.** ODTE's definition (ADR-0005), the per-twin
   targets, the margins and thresholds of every criterion, the reference
   arms and the primary arm (`ours-rule`).

## Consequences

- Campaign 2 measures a different quantity under the name ODTE than
  campaign 1 did, so the two campaigns are never pooled. The thesis has to
  say that the instrument changed and why.
- A pilot on fixed-replica arms only (the positive control in
  campaign-2-plan.md §F) has to show that under-provisioned is clearly worse
  than over-provisioned before campaign 2 is pre-registered. If it does not,
  campaign 2 is not run as designed.
- The completion event adds one asynchronous POST per real event in every
  arm. It is off the measured path, because the completion time is taken
  before it is sent.
- Every image of the Smart City services must be rebuilt with the patch.
  The environment manifest records their digests (fixed 04/10/2026).

## Reversal trigger

Revisit if the pilot shows that the completion path itself saturates
before the twins do (the completion queue or the Collector's queue grows),
or that `work_ms` does not set capacity (the one-replica knee does not move
with it). Revisit decision 1 if upstream KTWIN gains a native completion or
acknowledgement event: use that instead of the patch.
