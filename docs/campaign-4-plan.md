# Campaign 4 plan

> Part of the [thesis documentation](README.md). Builds on [campaign-4-findings.md](campaign-4-findings.md) (the audit), [campaign-3-plan.md](campaign-3-plan.md) and [pre-registration.md](pre-registration.md). The decisions are [ADR-0038](decisions/ADR-0038-one-utilisation-target-for-both-forms.md), [ADR-0039](decisions/ADR-0039-switch-on-exhaustion-with-a-sized-target-form.md) and [ADR-0040](decisions/ADR-0040-campaign-4-shared-twin-cpu-budget.md).

**Status, 12/11/2026: complete.** Launched 07/11/2026, restarted once under
deviation 6, finished 12/11/2026 05:46 CET: 100 of 100 records valid at
459f344. Under plan v5, all three manipulation checks pass and 10 of 11
confirmatory criteria pass; H5 (CPU per event) fails. Detail in
[bring-up-log.md](bring-up-log.md) (12/11/2026) and the Results chapter's
campaign 4 section. The measurement machine has been handed over; no further
runs are possible on it.

## Why

Campaign 3 showed the controller switching where serverless KTWIN coped, and
the switch costing latency, ODTE and CPU. The audit and the analytic model
say the execution form can only help when twins compete for a limited CPU
budget, and only against a serverless form sized by the same rule. Campaign
4 tests exactly that, approved by the supervisor, and every design choice
was made after campaigns 2 and 3 were read (disclosed).

## What changed (all merged on the development branch)

- **Fair sizing** (ADR-0038): rho\* = 0.70 and one per-replica in-flight
  target x\* = 2 for Knative and KEDA; controller floors and fixed arms
  sized by rho\*; a `serverless-tuned` arm.
- **Controller** (ADR-0039): backlog = ready + unacknowledged; switch only on
  observed serverless exhaustion plus a breach for 120 s; the target form
  sized before cutover (operator patch 0009, with a timeout and fallback);
  mode read back every pass; `fieldManager=eac`; every action logged.
- **Microservice lifecycle**: readiness probe, preStop, HPA scale-down
  policy (0009); graceful shutdown and completion retries (services patch).
- **Budget** (ADR-0040): a ResourceQuota on `requests.cpu` scoped to the
  `ktwin-twin` PriorityClass, set on every twin pod in both forms (operator
  patch 0010; Knative's priorityclassname flag); every twin requests 250m.
- **Measurement**: cost (pod-seconds, requested CPU and memory), unbiased
  pod starts, raw-edge counters, ready and unacknowledged queues, per-phase
  and per-loaded-twin metrics with the weakest loaded twin, quota and
  dispatcher observability, finer latency buckets.
- **Notifier**: Tehran time on every Bale message, `[C4]` label, run k of N.

## Scenario and arms

`smart-city-1n-shared-budget` (3300 s): parking spot and device, each at
base, then twice its one-replica capacity for 1500 s (the device 30 s
later), then base, under a budget set by rule (ADR-0040 Decision 4). Arms:
`ours-rule`, `ktwin-vanilla`, `serverless-tuned`, `all-microservice`, 20
runs each. Negative control `smart-city-1n-sustained-overload` (campaign 3's
scenario, no budget): `ours-rule` and `ktwin-vanilla`, 10 runs each. About
100 runs, about 104 hours at campaign 3's 62 minutes per run.

## Sequence and gates

1. **Device calibration** (`smart-city-1n-device-capacity-pilot`, fixed
   arms): its one-replica capacity replaces the placeholder in
   `systems.py` and `scenarios.json`; the budget is recomputed by
   `harness.budget`.
2. **Reference stress pilot**: `ktwin-vanilla` only, two runs under the
   budget. Gate: the weakest loaded twin's within-T_d share in the stress
   phase stays below 0.95 for at least 120 s in both runs, with quota
   saturation observed. One declared escalation (drop the spare pod); else
   campaign 4 is not run and that is reported. Exploratory once with
   Knative's default `scale-down-delay` 0.
3. **Functional rehearsal**: `ours-rule` under the budget and on the
   negative control; read only actions, reasons, cutover times, replica
   counts.
4. **Register plan v5** at its own commit; write the run matrix and the
   campaign conf; the author launches (root).

## Plan v5 (registered 07/11/2026)

[`experiments/matrix/pre-registration-v5.json`](../experiments/matrix/pre-registration-v5.json):
three manipulation checks (reference stressed, controller switched, no
switch in the negative control); H4 on the weakest loaded twin's within-T_d
share against `ktwin-vanilla` and against `serverless-tuned` (superiority,
0.64); H1 completion (1.05), latency (1.5x) and requested CPU (1.10, as
ADR-0017 promised); H5 CPU per event as a ratio (1.1); the negative
control's non-inferiority. No margin is new. The analytic model predicts
the H1 latency criterion fails; it is registered as confirmatory anyway.
