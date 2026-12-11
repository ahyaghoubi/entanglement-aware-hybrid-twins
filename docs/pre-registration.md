# Pre-registered analysis plan

> Part of the [thesis documentation](README.md). Prev: [Evaluation](evaluation.md) · Next: [Timeline](timeline.md). The machine-readable plan is [`experiments/matrix/pre-registration.json`](../experiments/matrix/pre-registration.json); the code that applies it is [`experiments/analysis/preregistration.py`](../experiments/analysis/preregistration.py).

**Version 1 registered 12/09/2026, at commit `5732ac2d`; version 2 amended
23/09/2026 before comparative measurements.** Version 1 remains in Git
history. Version 2 changes the confirmatory scenario IDs from five to one
neighbourhood, following the workload audit and ADR-0020. It preserves the
twelve criteria, references, metrics and numeric margins. The plan's
`git_sha_at_registration` identifies version 1; it is not a claim that
version 2 existed in that commit. Local functional pilots are not comparative
campaign results.

**Version 3, for campaign 2, registered 24/10/2026**
([`pre-registration-v3.json`](../experiments/matrix/pre-registration-v3.json),
[ADR-0031](decisions/ADR-0031-campaign-2-statistical-plan.md)). Its
`git_sha_at_registration`, `7e1d1673`, is the commit holding its criteria
unchanged; the registration commit only sets that field and the date. It
was registered after the capacity pilot (05/10/2026) fixed the scenario
rates and the ADR-0035 rehearsal (06/10/2026) passed, and before the first
campaign 2 run, with the launch seed committed alongside
([`campaign2-seed24102026.conf`](../experiments/campaign/campaign2-seed24102026.conf)).
Version 2 stays the plan for campaign 1; the two campaigns are never pooled.
One supervisor question was still open at registration: whether the expected
H4 tie against vanilla is an acceptable smaller claim. The author registered
the plan unchanged rather than strengthen the controller on the strength of
rehearsal behaviour.

**Version 4, for campaign 3, registered 03/11/2026**
([`pre-registration-v4.json`](../experiments/matrix/pre-registration-v4.json),
[ADR-0036](decisions/ADR-0036-campaign-3-sustained-overload.md),
[campaign-3-plan.md](campaign-3-plan.md)). **Written on 03/11/2026, after
campaign 2's verdicts were read.** Campaign 2's controller never switched a
mode, so its passes describe serverless KTWIN, not the controller; campaign 3
adds one scenario long enough to reach the controller's own switch trigger.
Every confirmatory v4 criterion depends on a manipulation check that each
`ours-rule` run actually switched, and no v4 margin or threshold is new: each
is one v3 registered for the same kind of contrast, enforced by
`experiments/tests/test_campaign3_plan.py`. H4 appears only as
non-inferiority, so a scenario chosen after the fact cannot reclaim the
superiority claim campaign 2 failed. Its `git_sha_at_registration`,
`a7329f9e`, is the commit holding its criteria unchanged; the registration
commit only sets that field and the date. It was registered after the
controller re-pilot on that code (03/11/2026,
[ADR-0037](decisions/ADR-0037-pilot-findings-release-guard-and-quiet-phase.md))
switched `ours-rule` to microservice in both runs, and before the first
campaign 3 run, with the launch seed committed alongside
([`campaign3-seed03112026.conf`](../experiments/campaign/campaign3-seed03112026.conf)).
Two post hoc changes precede it, both from the first pilot and both
disclosed in ADR-0037: the floor-release guard and the longer quiet phase.
Campaign 2's verdicts are unaffected.

**Version 5, for campaign 4, registered 07/11/2026**
([`pre-registration-v5.json`](../experiments/matrix/pre-registration-v5.json),
[ADR-0038](decisions/ADR-0038-one-utilisation-target-for-both-forms.md),
[ADR-0039](decisions/ADR-0039-switch-on-exhaustion-with-a-sized-target-form.md),
[ADR-0040](decisions/ADR-0040-campaign-4-shared-twin-cpu-budget.md),
[campaign-4-plan.md](campaign-4-plan.md)). **Designed after campaigns 2 and 3
were read**, which ADR-0038 to ADR-0040 and
[campaign-4-findings.md](campaign-4-findings.md) disclose. No v5 margin or
threshold is new: each is one v3, v4 or ADR-0017 registered for the same kind
of contrast, enforced by `experiments/tests/test_campaign4_plan.py`. Its
`git_sha_at_registration`, `271bb9f0`, is the commit holding its criteria
unchanged and the code every campaign 4 pilot ran (the running EAC's source
was checked byte-identical to it); the registration commit only sets that
field and the date. It was registered after ADR-0040 Decision 6's pilots, in
order: the device calibration, the reference stress pilot (gate passed in
both runs with no escalation) and the `ours-rule` functional rehearsal under
the budget and on the negative control; and before the first campaign 4 run,
with the launch seed committed alongside
([`campaign4-seed07112026.conf`](../experiments/campaign/campaign4-seed07112026.conf)).
The analytic model predicts the H1 latency criterion fails; it is registered
as confirmatory anyway.

This document completes **M1**, the milestone [timeline.md](timeline.md)
defines as "baseline reproduced + p95 latency reference pre-registered". It is
the half that had not been done.

## Why this exists

[evaluation.md](evaluation.md#method--rigour) already commits to adaptive
repetition counts, Holm-corrected nonparametric tests and effect sizes with
intervals. All of that controls how a comparison is *computed*. None of it
controls the thing most likely to go wrong in practice: **choosing what counts
as success after seeing the data.**

Every hypothesis in [problem.md](problem.md) has a phrase in it that is not
yet a decision rule — "within a pre-registered margin", "no worse than",
"above its per-twin target", "lower than the always-on baseline". Each of
those can be settled generously or strictly, and the temptation to settle it
generously arrives precisely when the numbers are in. Fixing them beforehand
is the only remedy, and it has to be done before the campaign because
afterwards it is not possible to do at all.

## What is registered

Twelve criteria: nine confirmatory, three exploratory. The full table with
per-criterion reasoning is in the JSON file; the decisions that required
judgement are argued below.

### The primary system under test is `ours-rule`, not `ours-predictive`

[ADR-0011](decisions/ADR-0011-rule-based-core-predictive-extension.md) makes
the rule-based controller **the contribution**, with forecasting as a
separately evaluated arm. The plan follows that: H1, H3, H4 and H5 are decided
on `ours-rule`. The predictive layer has exactly one confirmatory criterion of
its own, and it is the demanding one — it must beat KEDA's strongest built-in
policy on reaction time, which is the bar ADR-0011 set for it.

Registering this explicitly matters because the alternative is available and
tempting: reporting whichever of the two arms happens to do better on each
metric would be a defensible-sounding way of getting a better answer than the
thesis earned.

### Decisions are made on intervals, never on p-values

Every criterion here is a **one-sided statement about a contrast** — "not more
than 1.5× the reference", "better than the baseline by at least a small
effect". A Mann-Whitney *p*-value cannot express either, and using one would
invite the single most common error in this shape of analysis: **treating a
non-significant difference as evidence of equivalence.** Accepting H1 because
"the difference was not significant" would be exactly that, on the thesis's
headline hypothesis.

So each criterion is decided from a bootstrap confidence interval:

- **Non-inferiority** — the *upper* bound of the 95% CI on the ratio of
  medians must be at or below the margin. A noisy arm whose point estimate
  looks fine but whose interval runs past the margin **fails**, because the
  data have not established non-inferiority. There is a named regression test
  for exactly this case.
- **Superiority** — the *lower* bound of the 95% CI on the Vargha-Delaney
  effect size must reach the registered threshold.
- **Threshold** — every valid run must satisfy a bound, used where the target
  is literally zero and a statistical comparison would be theatre.

The Mann-Whitney tests and Holm corrections in
[`analysis/report.py`](../experiments/analysis/report.py) remain and are still
reported. They answer "do these differ at all", which is a different and
useful question. They do not decide a hypothesis.

### The H1 latency margin: 1.5×

This is the number M1 exists to fix, and it is argued at length in
[ADR-0017](decisions/ADR-0017-h1-latency-margin.md). In brief: the reference
is the over-provisioned baseline, which is this platform's latency *floor*;
Bellavista et al. measured serverless digital twins roughly an order of
magnitude worse than microservice equivalents, so a margin near 10× would be
satisfied by the exact failure mode the hybrid exists to avoid; a margin near
1.0 is unachievable by any configuration that actually saves anything. 1.5×
sits between, and H1's own restriction to non-real-time industrial
applications is what makes a 50% latency margin an acceptable trade at all.

### Effect-size thresholds, and why they differ

Vargha and Delaney's own conventions: 0.56 small, 0.64 medium, 0.71 large.

- **H4 against the published baseline: 0.64 (medium).** This is the thesis's
  central claim. A headline mechanism that produced only a barely-detectable
  advantage over the platform it extends would not have earned it.
- **H4 against the strongest reactive baseline: 0.56 (small).** The obvious
  sceptical reply to H4 is that a strong queue-aware autoscaler would have
  done as well with no entanglement signal at all. This criterion *is* that
  objection, registered in advance. The bar is lower because that baseline is
  genuinely strong and the honest expected margin over it is narrower.
- **H5 against always-on: 0.64 (medium).** Scale-to-zero's whole
  justification is that it saves a substantial amount.
- **H2 reaction time: 0.56 (small).** Requiring the lower bound to clear a
  small-effect threshold, rather than merely to exceed 0.5, means a
  statistically detectable but practically negligible advantage does not count
  as beating the baseline.

### Exclusion rule

**A run is excluded if and only if a fidelity monitor marked it invalid.**
That is the entire rule. One monitor was added after registration and
deliberately changes no rule: `degradation_injected` fails a degradation run
whose degradation did not happen
([ADR-0018](decisions/ADR-0018-degradation-injection-and-reaction-time.md)).
It is not a new exclusion criterion — it is the existing one, applied to a
failure the monitors previously could not see. Without it,
`smart-city-1n-device-dropout` would have run as an ordinary steady-load run,
passed every monitor, and decided four criteria on a scenario in which nothing
was degraded. Those monitors are pre-declared in
[evaluation.md](evaluation.md#method--rigour), and the judgement is made by
the harness at collection time against fixed criteria — never later, while
looking at the numbers. No other exclusion is permitted, and invalid runs are
reported with their reasons rather than disappearing.

### Confirmatory versus exploratory

Exploratory criteria are reported with their intervals and **never contribute
to a confirmatory verdict**. Three are registered as exploratory:

- **RQ4 / edge placement**, because the whole phase is contingent on the scope
  lock ([ADR-0006](decisions/ADR-0006-scope-lock.md)). A confirmatory verdict
  must not depend on a phase that may be cut — there is a test asserting no
  confirmatory criterion names a contingent scenario.
- **Joules per event**, matching evaluation.md's own designation of energy as
  a best-effort secondary measure. Registering it as confirmatory would claim
  a confidence the instrument does not support.
- **Cold-start-to-serving time**, which is descriptive evidence for H3 rather
  than something the thesis stakes a claim on.

Anything not in the plan is exploratory by definition and must be labelled as
such wherever it is reported.

## The gap this exercise exposed, and its closure

Writing the plan down forced a check that had not been made: at registration,
**the harness collected four of the ten metrics the plan names.** H1 and H5's
primary measure were instrumented; H2, H3 and — most seriously — **H4, the
thesis's central claim**, were not instrumented at all.

Five of the six were implemented the same day (12/09/2026), each verified
against the live cluster rather than only in tests:

| Metric | Source | Live evidence |
|---|---|---|
| `odte_ge_target_fraction` | Prometheus, per-interface `ktwin_odte` against **its own** target | With two healthy interfaces and one deliberately degraded, returned `0.667` and correctly named the failing interface |
| `odte_ge_target_fraction_weakest` | as above, weakest-link view (ADR-0008) | Returned `0.0` for the degraded interface — the failure the mean partly hides |
| `manual_tuning_actions` | the arm's own overlay patch file | `0` for `ours-rule` and `ktwin-vanilla`, `6` for each fixed-replica arm — exactly the H3 discrimination |
| `cold_start_to_serving_time` | Kubernetes API pod timestamps | Measured a real cold start after forcing a scaled-to-zero twin to start |
| `joules_per_event` | RAPL counter **delta** | Correctly unavailable on this host, with the reason |

**The sixth was closed on 13/09/2026, and it was blocked on something real.**
`reaction_time` needs a degradation injector firing at a known instant, and
`experiments/scenarios/degradation-injectors.json` was **definition only** —
`matrix.py` loaded and validated the injectors, and no code executed them.
Implementing them ([ADR-0018](decisions/ADR-0018-degradation-injection-and-reaction-time.md))
closed the gap: `missing_expected` is now empty, which is the statement that
**every pre-registered criterion has an evidence path.**

| Metric | Source | Live evidence |
|---|---|---|
| `reaction_time` | Prometheus, first change in twin-workload pod count after the run's stimulus | A real run with the injector firing returned `3 → 5 pods at +15.0s`; a second run, with the count steady, correctly reported no reaction rather than the window length |

Two things about that metric are worth knowing before reading a verdict on
H2. It is decided on **pod count**, not on the EAC's own action counters,
because the criterion's reference arm runs with no EAC and an observable that
exists for only one side of a comparison cannot decide it. And **"no reaction"
is recorded as unmeasured, not as the window length** — a censored observation
reported as a measurement would be the largest value in every sample and would
systematically flatter whichever arm reacted least.

The gap was pinned throughout by a test that *asserted* it rather than
skipping it. That test now asserts the empty set, so the gap cannot silently
reopen.

### Silent failures this found

Implementing `cold_start_to_serving_time` surfaced a defect of the class that
has dominated this project's late-stage findings. The obvious pod selector,
`ktwin/twin-interface`, **matched zero pods in the entire namespace**: that
label belongs to the *microservice* form's pod template, while a
serverless-mode twin runs as a Knative revision labelled
`serving.knative.dev/service`. Serverless is the default mode and most of the
campaign, so the metric would have been permanently and silently unavailable
— and "no cold start occurred" is a perfectly plausible reading of that.
Fixed by matching either label against the declared interface list, with a
named regression test.

Implementing `reaction_time` found the same shape twice more. The obvious
pod-count selector `pod=~"<interface>-.*"` also matches each interface's own
permanent `-dispatcher-` Deployment — 6 of 8 matching pods on the live
cluster — so a dispatcher restart would have read as the platform reacting.
And the harness ran its load commands **sequentially**, so a 900-second
scenario with two generators produced an 1800-second window in which the two
loads never coincided; a device-dropout injector firing 300 seconds in would
have fired while no device was publishing at all. Neither is a metric bug
exactly, and neither would have produced anything that looked wrong.

## Deviations

If a threshold, metric or comparison in the plan has to change after any
measurement exists, the change is a **recorded deviation**, never an edit:

1. Bump `version` in the plan file and add the new criterion alongside the old
   one rather than replacing it.
2. Record in this section what changed, when, why, and whether any data
   existed at the time.
3. Report both the original and the revised verdict in the results chapter.

**Deviation 1 (04/10/2026): the `manual_tuning_actions` counter,
[ADR-0028](decisions/ADR-0028-manual-tuning-actions-counter.md).** After the
campaign, and after its verdicts were read, the H3 counter was found to count
the replica-bound reset that every arm's overlay has carried since
24/09/2026, so every arm recorded 6 where this plan registered 0 for
`ours-rule` and `ktwin-vanilla`. The criterion, metric, threshold and the
registered expected values are unchanged. The counter is corrected to match
them, and the records are recounted at analysis time. The plan's `version`
is not bumped, because no criterion changed. Both verdicts are reported:
`H3-zero-manual-tuning-actions` is FAIL (0/30) as the campaign's code
computed it, and PASS (30/30) as corrected; `--no-corrections` reproduces
the first.

**Deviation 2 (05/10/2026): stratified re-analysis of campaign 1,
[ADR-0031](decisions/ADR-0031-campaign-2-statistical-plan.md).** After the
verdicts were read, the criteria naming two scenarios (H1 latency,
throughput and cost; H5) were found to pool scenarios whose run counts per
arm differed after the adaptive rounds, mixing scenario levels. `python3 -m
analysis --stratified` decides each such criterion by intersection-union
(each scenario on its own runs, all must pass) into
`verdicts-stratified.md`, under a banner, beside the registered
`verdicts.md`. Two verdicts change, FAIL to PASS, and neither may be read as
a win: **H1 throughput** passes because campaign 1's throughput is the
offered rate, identical in every arm by construction, and **H1 cost** passes
within each scenario on namespace CPU, the measure that leaves out the
platform overheads that differ between arms. Its registered FAIL was also
seed-dependent (see `verdicts.md`, Seed stability). Every other verdict is
unchanged. Both sets are reported in the results chapter, with the reasons
campaign 1 could not decide H1 latency, throughput or H4
([campaign-2-plan.md](campaign-2-plan.md)).

**Deviation 3 (24/10/2026): campaign 2's arrival-rate monitor, before any
valid run.** One run of campaign 2 had finished when the
`achieved_vs_intended_arrival_rate` monitor was found unable to pass any
campaign 2 run: it did not recognise two of the new arrival profiles, and it
compared every publish, including device cadence, against a load-only
intended rate ([bring-up-log.md](bring-up-log.md), 24/10/2026). The monitor
now compares the load interface's own publishes against the mean of its
schedule. No criterion, margin, threshold, reference arm or the exclusion
rule changed, so plan v3 is not bumped. The single affected record was
invalid and was never analysed. While diagnosing it, a read of its fidelity
section displayed some per-instance values incidentally; nothing was
compared or used. It is kept outside the run directory, and its slot runs
again under the same seed. Runs from the restart carry the fixed commit in
`git_sha`.

**Deviation 4 (25/10/2026): campaign 2 restarted with a clean pre-window
state, after 44 of 314 runs.** Two runs, `ours-predictive` capacity-burst
rep001 and rep003, came back with `reaction_time_s` not assessable, both
valid. The diagnosis ([bring-up-log.md](bring-up-log.md), 24/10/2026 and
25/10/2026) found that the harness let one run's conditions carry into the
next. First, it applied the next arm *before* the ADR-0023 queue gate, so the
next arm's own forms drained the previous arm's backlog (about 7,000
parkingspot messages left by `under-provisioned`), and the gate then recorded
an empty broker. Second, a scale-up just before the window, from that drain
or from the lead-in waking a serverless form from zero, was held by
Knative's 5 m `scale-down-delay` and released inside the quiescence window.
The same carry-over can start any serverless or hybrid arm's window warmer
than its own steady state, which affects every metric, not only H2, and
ADR-0023 exists to prevent exactly that. Two harness changes: the queue
gate now drains under the previous arm before the switch, and the lead-in
continues past `LEAD_IN_SECONDS` until the twin workloads' summed desired
replicas (the reaction metric's own observable) have held for 360 s, up to
900 s, with the outcome recorded in `fidelity.lead_in.settle`. No criterion,
margin, threshold, reference arm, metric definition or the exclusion rule
changed, so plan v3 is not bumped; a lead-in that does not settle does not
invalidate a run.

The campaign restarts from its first run under the same seed and run order.
The 44 records are kept outside the run directory and are never analysed or
pooled. The notifier's structural check had run over them (it reports only
missing metrics and pipeline errors, no verdicts). During the diagnosis the
per-run reaction outcome (reacted, censored, not assessable) of the first 43
was listed (the 44th, `keda-reactive-strongest` rep004, finished later and
was not read), and the pre-onset replica counts and queue depths of rep003 were
read. No latency, ODTE, cost or reaction-time value was compared between
arms. The restart is justified by the pre-window state those reads
revealed, not by any outcome. Runs from the restart carry the fixed commit
in `git_sha`.

**Deviation 5 (proposed 03/11/2026, not made; recount added 12/11/2026):
campaign 2's `manual_interventions` counter.** After campaign 2's verdicts
were read, `H2-zero-manual-interventions-v3` failed (0 of 26 `ours-rule`
work-degradation runs at zero) because the counter treats any in-window
write by a field manager outside its allow-list as a human action, and on
k3s the Deployment controller writes as `k3s`, not
`kube-controller-manager`; every such write seen live was a Deployment
`status` update ([bring-up-log.md](bring-up-log.md), 03/11/2026). The
correction (dropping `k3s`'s writes, as deviation 1 corrected the tuning
counter) would change a verdict after it was read, so it was left to the
author and supervisor, and it has not been made: the registered verdict
stays FAIL.

As an exploratory sensitivity check only, the records were recounted on
12/11/2026 from each record's own counter detail (the writer of every
counted write is named there). The recount reproduces the registered count
in all 314 records, and without `k3s`'s writes **every run of every arm in
every scenario records zero**, including fixed-replica arms with no
controller. So the corrected criterion would pass, but it would pass for
every arm and therefore says nothing about the controller. The Results
chapter reports both. Reversal: the author and supervisor decide to apply
the correction, in which case it is recorded here as made, with the
corrected verdict beside the registered one.

**Deviation 6 (07/11/2026): campaign 4 restarted with the weakest-loaded
metric written, after one complete run.** Campaign 4 launched at 19:08 CET.
Its first record (`smart-city-1n-shared-budget__all-microservice__rep001`)
was valid, but the notifier's structural check reported it missing
`within_td_share_loaded_stress_weakest_loaded`, the metric of
`MC-reference-stressed-v5` and both H4 criteria of plan v5. The harness
collected it (`harness.campaign4.collect_secondary_loaded`), then the record
writer dropped it: `run.py` writes only metric names from fixed lists, and
this name, like the per-interface `<metric>__device` copies, depends on the
scenario's loaded interfaces, so it sat on none. It was not listed in
`omitted_metrics` either, so nothing in the record showed the loss. The
stress pilot's gate did not catch it because the gate queries Prometheus
itself rather than reading a record ([bring-up-log.md](bring-up-log.md),
07/11/2026). The writer now asks `campaign4.secondary_loaded_metric_names`
for the scenario's names, and a test checks that a written dry-run record of
every campaign 4 cell carries every plan v5 criterion's metric. No
criterion, margin, threshold, reference arm, metric definition or the
exclusion rule changed, so plan v5 is not bumped.

The campaign restarts from its first run under the same seed and run order.
The complete record, and the partial second run (`serverless-tuned`
rep001, stopped in flight), are kept outside the run directory and are never
analysed or pooled. During the diagnosis the first record's fidelity section
and metrics were displayed, including its two loaded interfaces'
`within_td_share_loaded_stress` (1.0 and 0.999803); that is one run of one
arm, `all-microservice`, which is a reference only in the exploratory
`X-weakest-within-td-vs-always-on-v5`. No value was compared between arms
and the second run was not read. The restart is justified by the missing
metric, not by any outcome. Runs from the restart carry the fixed commit in
`git_sha`.

The restart itself then failed its first run's arm switch twice, before any
load: the stopped run's serverless pods still held the shared CPU budget, so
the operator's switch of three unloaded twins to microservice timed out
(patch 0009, 300 s) and, as designed, was not retried while their spec was
unchanged; re-applying the arm never changes the spec. The marker was
cleared by hand (a status write, 21:12 CET), the switches completed and the
first run started. The harness now clears that marker itself while it waits
for an arm (at most three times per interface, before the window) and waits
up to 900 s instead of 180 s, since the operator's own timeout is 300 s.
The campaign is restarted once more so that every record carries that
commit; the in-flight run had only started its lead-in and was not read.

## How a verdict is produced

```bash
make analyse    # writes experiments/results/verdicts.md alongside the comparison tables
```

The verdict table is headed by the registration date and commit, because a
verdict means nothing unless the rule that produced it was fixed beforehand.
If any input record is marked synthetic, the table is headed instead by a
banner saying the verdicts are not results — a verdict table being precisely
the artefact somebody would quote without checking its provenance.

An undecided criterion is **not** a passing one. It means the runs needed to
test it do not exist, or did not survive the fidelity monitors.
