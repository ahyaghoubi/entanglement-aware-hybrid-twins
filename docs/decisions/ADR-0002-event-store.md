# ADR-0002: Event store on a single-machine testbed

Date: 19/06/2026 · Status: **proposed** (decide in P1)

## Context
KTWIN uses **ScyllaDB** (via its Operator) for the event store. ScyllaDB is RAM-hungry and assumes multi-node; the thesis testbed is a **single machine** ([evaluation.md](../evaluation.md)). The event store is also the source the ODTE Collector may read from.

## Options
1. **Full ScyllaDB** (multi-pod) — faithful to KTWIN, heaviest on RAM.
2. **Single-node ScyllaDB** — lighter, same API/semantics, less realistic at scale.
3. **Cassandra-compatible lighter store** — similar API; deviation from KTWIN.

## Decision (proposed)
Default to **single-node ScyllaDB** under the *minimal profile*; allow full ScyllaDB if hardware permits (≥32 GB RAM). Record the choice and its scaling implications as an external-validity note.

## Consequences
- Event-store throughput is not the variable under test (the controller is), so a single node is acceptable; state this explicitly.
- If the ODTE Collector reads from the store, keep queries light (recent rows / windowed) to avoid contention.
