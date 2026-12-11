# Campaign 3 plan

> Part of the [thesis documentation](README.md). Builds on [campaign-2-plan.md](campaign-2-plan.md), [pre-registration.md](pre-registration.md) and the 03/11/2026 entries of [bring-up-log.md](bring-up-log.md). The decision is [ADR-0036](decisions/ADR-0036-campaign-3-sustained-overload.md).

**Status, 06/11/2026: complete.** 60 of 60 records valid; manipulation
check passes (the controller switched in every `ours-rule` run), 1 of 4
hypothesis criteria passes, H1 latency, H4 and H5 fail. Diagnosis in the
06/11/2026 entries of [bring-up-log.md](bring-up-log.md); results in
`thesis/chapters/08-results.tex`, section "Campaign 3".

**Status, 03/11/2026: plan v4 registered (seed 03112026); launch on the
measurement machine.** The first controller pilot passed its gate but showed
floor flapping and a late revert, both addressed by
[ADR-0037](decisions/ADR-0037-pilot-findings-release-guard-and-quiet-phase.md);
the re-pilot on that code passed the same gate (bring-up log, 03/11/2026).
Nothing measured.**

## Why

Campaign 2 was sensitive (all manipulation checks passed), but its
controller never switched a mode in any run, so every pass describes
serverless KTWIN, not the controller. The switch rule (ADR-0034) needs
parking-spot arrivals above one replica's capacity (14.7/s) for 600 s, and
campaign 2's longest overload lasted 90 s. Campaign 3 asks the question
campaign 2 could not: **when the controller does switch, does it pay
against the same platform that never switches?**

It is designed after campaign 2's verdicts were read. The safeguards are
these: every margin is a v3 margin, H4 is tested only as non-inferiority,
and a manipulation check makes everything not testable unless the
controller acted.

## Scenario

`smart-city-1n-sustained-overload`, 3300 s, staircase on the parking spot's
own rate (device cadence on top, as in campaign 2):

| Phase | Seconds | Rate | Why |
|---|---|---|---|
| Base | 300 | 5.9/s (0.4 mu1) | campaign 2's base rate |
| Overload | 1500 | 29.4/s (2 mu1) | campaign 2's ramp peak; switch expected near +600 s into the phase, then about 132 s of cutover |
| Quiet | 1500 | 5.9/s | the 600 s revert dwell, one restart of it, and the cutover (ADR-0037; 900 s left the revert at the window edge) |

mu1 = 14.7/s is one 250m replica's capacity at `work_ms` 15, from the
05/10/2026 capacity pilot. No rate is new.

## Arms and runs

`ours-rule` (primary), `ktwin-vanilla` (reference) and `all-microservice`
(exploratory), 20 runs each, complete ABBA blocks, no adaptive rounds:
60 runs, roughly 70 hours. `run-matrix-campaign3.json`.

## Plan v4 (draft)

[`pre-registration-v4.json`](../experiments/matrix/pre-registration-v4.json).
Confirmatory, all `ours-rule` against `ktwin-vanilla`, each gated on
`MC-controller-switched-v4` (every valid `ours-rule` run switches to
microservice at least once):

| Criterion | Kind | Metric | Margin (v3 source) |
|---|---|---|---|
| H5 | superiority | twin CPU per event | A12 0.64 (H5 v3) |
| H1 latency | non-inferiority | end-to-end p95 | 1.5x (H1 latency v3) |
| H1 completion | non-inferiority | completion ratio | 1.05x (H1 throughput v3) |
| H4 | non-inferiority | ODTE-at-target fraction | 0.02 difference (dropout control v3) |

Exploratory: CPU per event against `all-microservice` (1.1x), a revert
observed in the quiet phase, and joules per event against vanilla.

## Harness change

Records now carry what the EAC did: `eac_switches_to_microservice`,
`eac_switches_to_serverless` and `eac_microservice_seconds` from the
commanded-mode gauge, and `eac_actions` (everything but `NoAction`) from
`eac_actions_total`, with per-interface and per-kind detail under
`fidelity.campaign2`. Arms without an EAC have none of these, never 0.

## Next, on the measurement machine

1. **Controller pilot** (ordinary user, no root). Run from a scratch copy
   of the commit that holds this plan, never the campaign checkout:

   ```bash
   cd ~/work/c3-pilot
   PYTHONPATH=src:experiments ~/work/venv/bin/python3 -m campaign.pilot \
       --kubeconfig ~/.kube/config --out ~/work/c3-pilot-runs \
       --scenario smart-city-1n-sustained-overload --arms ours-rule \
       --rehearsal --reps 2
   ```

   Read only `mode_changes` and the EAC log from each record. **Pass:** a
   switch to microservice in both runs, early enough to leave at least
   300 s of overload in the microservice form. Do not read latency, CPU or
   ODTE from the pilot. There is no reference arm, so nothing is comparable,
   and nothing is tuned on it.
2. **Register plan v4** at its own commit if the pilot passes: set
   `registered_on` and `git_sha_at_registration` (the commit holding the
   criteria unchanged), choose and commit the launch seed in a
   `campaign3-seed<seed>.conf` from
   [`campaign3.conf.example`](../experiments/campaign/campaign3.conf.example),
   and update `test_plan_v4_is_a_draft_until_the_pilot`. **Done 03/11/2026:**
   SHA a7329f9, seed 03112026
   ([`campaign3-seed03112026.conf`](../experiments/campaign/campaign3-seed03112026.conf)).
3. **Launch** (root): bring the machine checkout to the registration commit,
   install the conf as `/etc/thesis-campaign.conf` (keep campaign 2's as
   `.campaign2`), point the notifier's `RUNS_DIR` at `~/work/campaign3/runs`,
   and start `thesis-campaign.service`.
4. **Analyse** with
   `--pre-registration experiments/matrix/pre-registration-v4.json`, and
   report beside campaign 2, never pooled.

If the pilot shows no switch, stop. Diagnose the controller or the
observable; do not raise the load until something happens (ADR-0036
reversal trigger).
