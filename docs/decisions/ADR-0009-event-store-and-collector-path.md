# ADR-0009: Single-node event store, and the ODTE Collector off the store's path

Date: 02/09/2026 · Status: **accepted (provisional — supervisor confirmation pending, [open-questions.md Q4](../open-questions.md))** · Supersedes [ADR-0002](ADR-0002-event-store.md)

## Context
[ADR-0002](ADR-0002-event-store.md) proposed single-node ScyllaDB for the single-machine testbed but left two things open: whether that is acceptable for evaluation validity, and whether the ODTE Collector reads from the store. The second question turns out to matter more than the first. If the collector queries the event store on the measurement path, then store contention appears *inside* the metric that the thesis is trying to control — the observation term of Eq. (2) would include the collector's own read latency, and every ODTE number would be entangled with a component that is not under test.

## Decision
1. **Default to single-node ScyllaDB**, as [ADR-0002](ADR-0002-event-store.md) proposed, under the minimal profile; full multi-pod ScyllaDB only if the machine has headroom. Fallback ladder, in order: single-node Scylla → single-node Cassandra → embedded/lightweight store. Whichever is used is recorded in the environment manifest of every run.
2. **The event store is not the variable under test, and is therefore held identical across all arms.** Every baseline and every treatment in [evaluation.md](../evaluation.md#baselines) runs against the same store configuration, with the same documented page-cache pre-warm. Any change to the store invalidates a whole campaign, not one run.
3. **The ODTE Collector does not read the event store.** It is a Knative **Trigger sink**: it receives CloudEvents from the broker and computes T, R and A from event metadata in memory. Consequences: the metric never waits on a database, the collector adds no read load to the store, and the observation term stays a property of the platform's event path rather than of the store's query performance. This reverses the "or reads recent ScyllaDB rows" option left open in [design.md](../design.md#the-odte-metric-made-concrete) and [ADR-0002](ADR-0002-event-store.md).
4. **The store keeps its KTWIN role** (twin state history, and the substrate for the optional anomaly showcase). Only the metric path is moved off it.
5. **Collector state is bounded and reported.** Sliding windows are in-memory, per (interface, instance, direction), bounded by the window length and pruned on scrape; the collector's own CPU time and event throughput are exported as metrics so the overhead required by [evaluation.md](../evaluation.md#metrics--hypotheses) is measured, not assumed.

## Consequences
- Restart semantics: an in-memory collector loses its window on restart, so ODTE has a warm-up gap of one window after any collector restart. Runs must discard the first window (documented in the harness's steady-state handling) rather than reporting a spuriously low ODTE.
- The collector is now a single point of measurement. Its accuracy is therefore validated against a synthetic trace with known T/R/A before any comparative claim — the RQ1 requirement in [evaluation.md](../evaluation.md#threats-to-validity), implemented as `python3 -m odte_collector.validation`.
- Losing the store from the metric path also loses the ability to recompute ODTE retrospectively over history. Accepted: the raw event stream can be captured per run if a retrospective recomputation is ever needed, and that is cheaper than paying store latency in the live metric.
- Scaling implications of a single node remain an external-validity note, as [ADR-0002](ADR-0002-event-store.md) said.

## Reversal trigger
Reverse item 3 only if the broker cannot deliver events to a sink at the rates the campaign needs (i.e. the collector becomes the bottleneck rather than the dispatcher tier). The measurable symptom is the collector's own queue/lag metric rising with load; in that case the collector moves to sampling — a documented sampling rate with its effect on `T`'s confidence stated — before it moves back onto the store.
