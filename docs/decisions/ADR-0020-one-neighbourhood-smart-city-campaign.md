# ADR-0020: Admit one Smart City neighbourhood as the core workload

Date: 23/09/2026 · Status: accepted, before comparative measurements

## Context

ADR-0019 blocked comparative runs because the minimal pinned Smart City sample
had invalid Twin Instance relationships, the claimed five-neighbourhood graph
had not been built, and upstream publishers did not define the fixed cadence
used by the ODTE collector. The original analysis plan (version 1, committed at
`5732ac2d`) named five-neighbourhood scenarios in confirmatory criteria. No
comparative campaign data existed when this decision was made.

## Decision

Use a thesis-authored, repaired 24-instance slice of the pinned six-interface
Smart City sample as the core workload. Keep five-neighbourhood runs contingent
until their 120-instance graph and 20–160 Hz profile pass live validation.
The core matrix has a 5–40 Hz ramp, a 5→40 Hz burst and a 20% streetlight
publisher dropout. It covers seven active systems in 21 cells. The original
pre-registration remains in Git history; version 2 substitutes these one-
neighbourhood scenario IDs before data, while preserving all twelve criteria,
comparators, metric definitions and numeric margins.

Only parking spot, streetlight and device have direct physical PT→DT
publishers in the selected slice. Set thesis-controlled nominal periods to
30, 60 and 60 seconds respectively. Set each T_d to the largest collector
histogram boundary no greater than one tenth of its nominal period: 2, 5 and
5 seconds. Generate one nominal update per identity per period, staggered
across the period. Extra offered load uses the parking spot identity. Under
device dropout, 20% of streetlight identities stop publishing for 300 seconds;
those missing messages are not backfilled. No PT→DT target is assigned to
pole, off-street parking or neighbourhood.

The 24-instance graph was admitted by the dedicated local API server and all
relationships resolved. The pinned pole interface's `refNeighborhood` target
spelling is corrected in every arm to match its instance links and the real
target interface; a live check confirms all declared relationship names and
target types match the repaired instances. A 65-second QoS 1 pilot delivered 407 of 407
messages to the collector and exercised all twelve physical publisher
identities. A real campaign must recheck the exact inventory before each
workload and pass host preflight and fidelity monitors.

## Consequences and reversal trigger

This is a scaled, controlled workload; its graph repairs and fixed cadence
cannot be attributed to upstream KTWIN. Saturating one parking spot is also
a narrower stress pattern than even load across the neighbourhood. The local
pilot establishes delivery and the nominal per-identity schedule, not
15-minute 40 Hz capacity or a comparative result. Reopen five-neighbourhood
scope only after the 120-instance graph is live, every intended publisher is
observed, and full-profile fidelity and capacity pass before measurement.
