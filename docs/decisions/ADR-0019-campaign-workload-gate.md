# ADR-0019: Block comparative runs until workload provenance is valid

Date: 23/09/2026 · Status: accepted; one-neighbourhood gate lifted by ADR-0020

## Context

The Smart City matrix named six real upstream Twin Interfaces, but its old
instance counts and types were generic placeholders. Parsing the pinned DTDL
shows 24 sample Twin Instance objects across six types; the current cluster
only admits eleven of them because four types have invalid relationship
targets. The five-neighbourhood expansion has not been built. The upstream
device publishers use variable windows and periods, so the prototype's
per-interface nominal periods and timeliness thresholds are author-set,
despite earlier prose saying the thresholds were derived from source cadence.
The diurnal rate file was a smooth synthetic shape although the matrix named
the Huawei trace. These facts are detailed in
[workload-audit.md](../workload-audit.md).

## Decision

The workload descriptions now use the real source type names and counts, but
both carry `campaign_ready: false`. The real campaign driver checks this
before applying any system arm. Dry runs can still test pipeline shape.
Lifting the gate requires an admitted and observed instance inventory,
publisher schedules for every tested interface, a stated rule for deriving
`T_d`, and consistency between the collector, overlays and scenario files.

The diurnal scenario is contingent until its trace sample and capacity scale
are pre-registered and a persistent MQTT publisher has passed fidelity checks.
The local Huawei day-0/function-28 preparation is a shape pilot, not a
campaign input. Mac functional pilots stay under `.local/pilots/`; their
latencies and throughput are never thesis comparison results.

Each system overlay also sets both replica bounds explicitly. A fixed arm
must not leave `minScale`/`maxScale` on a later reactive arm. The first Mac
cross-arm pilot discovered that leak; generated overlays now clear the lower
bound and restore the upstream maximum of 20 for nonfixed arms.

## Consequences

The current matrix cannot accidentally emit a real run named after a
workload whose source and timing are unvalidated. Workload and trace readiness
are visible as data, not buried in prose. The cost is that the comparative
campaign remains blocked until the inventory, cadence and capacity work is
finished. The local cluster can still be used for integration and regression
checks, with exact restoration verified after each pilot.

## Follow-up on 23/09/2026

[ADR-0020](ADR-0020-one-neighbourhood-smart-city-campaign.md) records the
repaired 24-instance graph, declared publisher cadence and derived targets.
The one-neighbourhood workload now passes this specific gate; the
five-neighbourhood workload and diurnal replay remain contingent. The
original blocked state above is retained as decision history.
