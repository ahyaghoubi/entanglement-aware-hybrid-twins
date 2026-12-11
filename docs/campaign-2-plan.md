# Campaign 2 plan

> Part of the [thesis documentation](README.md). Builds on [evaluation.md](evaluation.md), [pre-registration.md](pre-registration.md) and the 04/10/2026 entries of [bring-up-log.md](bring-up-log.md), which hold the evidence for everything summarised here.

**Status, 24/10/2026: plan v3 registered, launch pending on the measurement
machine (root steps below).** Deployed and rehearsed 05-06/10/2026 (ADR-0035
rehearsal passed); nothing measured.

**Earlier status, 05/10/2026: built and tested offline, not yet deployed, nothing
measured.** Every section A-E below is implemented; what remains is in
"Next, on the measurement machine" at the end. The author decided the three
open scope questions on 04/10/2026 (patch the services, add synthetic
work, add kube-state-metrics: [ADR-0029](decisions/ADR-0029-campaign-2-instrument-and-workload.md)),
and the configuration and statistics are in [ADR-0030](decisions/ADR-0030-campaign-2-platform-and-controller.md)
and [ADR-0031](decisions/ADR-0031-campaign-2-statistical-plan.md). The
original draft follows.

**Draft, 04/10/2026.** It comes from
a review of campaign 1 (seed 29092026, 350 valid runs) by five read-only
investigations: the controller, workload sensitivity, a validity audit of
every metric, statistical design, and platform overhead. They used the run
records, the code, and a Prometheus export of the last two adaptive rounds
taken before retention expired. Items marked **decision** need the author,
and some the supervisor, before campaign 2 is pre-registered.

## Why campaign 1 cannot answer its questions

Every arm ran correctly and every record passed its fidelity monitors. The
problem is that most metrics did not observe the twin services, and the
load never stressed them.

| Criterion | What was actually measured | Recomputable for campaign 1? |
|---|---|---|
| H1 latency (PASS) | k6 time until the **broker ingress accepted** the event; the twins are not on that path | No |
| H1 throughput | the offered rate, identical across arms by construction, since before registration | No twin-side rate exists |
| H1 cost | all CPU in namespace `ktwin` (Scylla is ~42%), pooled over scenarios; the FAIL depends on the bootstrap seed | Yes, stratified (deviation) |
| H2 interventions (PASS) | 0 in every arm, fixed-replica arms included: it cannot fail | No |
| H2 reaction time | pod-count changes, contaminated by a timestamp boundary bug, the previous arm's terminating pods and Knative churn; censored runs dropped | Only a sensitivity table |
| H3 tuning actions | corrected by [ADR-0028](decisions/ADR-0028-manual-tuning-actions-counter.md) | Yes (done) |
| H4 ODTE (both) | the collector is a **separate Trigger subscriber**, parallel to the twins, so ODTE cannot see them; timeliness was 1.0 throughout, and the score is window warm-up, device cadence and the dropout schedule | No (series not stored) |
| H5 CPU per event | as H1 cost; the hybrid never left serverless | Yes, stratified |

The controller never acted. It watched one arbitrary instance per
interface, its RabbitMQ credentials were missing, and its queue names
carried another cluster's broker UID. It could not have helped anyway: the
only backlog was on a queue it does not govern, caused by every twin
Trigger delivering one message at a time (parallelism 1), which no replica
count changes. Under-provisioned (one replica) matched over-provisioned
(eight) on every metric: **the positive control failed.**

**Campaign 1 is therefore reported as an insensitive campaign, not as
evidence against the approach.** Its registered verdicts stay as they are,
with these findings beside them.

## Already fixed (offline, tested, not yet deployed)

| Fix | Commit |
|---|---|
| H3 counter; verdicts list corrections; `--no-corrections` | `b09e90f` |
| Verdict wording for `higher_is_better` ratios | `cb3ce4c` |
| EAC reads the weakest instance (ADR-0008) | `0ff4187` |
| EAC RabbitMQ credentials from `rabbitmq-default-user`, not optional | `0ff4187` |
| EAC resolves the broker UID in queue names at runtime | `3feda5f` |
| ODTE lead-in: one collector window of steady publishing before each measured window; `odte_lead_in` monitor | `972792a` |
| Per-instance ODTE series kept in every record | `972792a` |
| Git SHA as root; image digests in records; `git_dirty` false negative | `9dd32db`, `8c2f2e2` |
| Intersection-union over scenarios (opt-in per criterion); seed-stability section in `verdicts.md` | `ebc2db0` |

## What campaign 2 needs

### A. An instrument that sees the twins (**decision**: thesis scope)

1. **Measure after the twin.** Each twin emits a completion event carrying
   the producer's timestamp, and the collector subscribes to completions,
   not to raw events. Then ODTE, end-to-end latency and processed rate all
   come from the same place, and they all respond to what the arms change.
   The Smart City services do not emit completions, so this needs either a
   small patch to each service or a wrapper. That is a change to upstream
   demo code the project has so far avoided. Estimate: 2-4 days.
2. **Millisecond producer time.** The mqtt-dispatcher stamps whole seconds,
   so every observation carries up to 1 s of rounding. Use the publisher's
   body timestamp, or patch the dispatcher to RFC3339Nano.
3. **Metrics named by what they measure, with units.** Ingress-accept
   latency and end-to-end latency are different quantities. Today both are
   called `latency_p95`, and one is in milliseconds from a different source.
4. **Cost the arms can move.** Report twin-path CPU (twin, queue-proxy,
   per-interface dispatchers, Knative/Kourier/KEDA/operator, EAC) and
   node-level CPU, with shared infrastructure reported separately. Today
   the twin path is 6-10% of `cost_proxy`, and the KEDA and Knative
   overheads sit outside it.
5. **Per-queue depth** (`rabbitmq_detailed_*`, already scraped).
6. **Reaction time from replica counts**, via kube-state-metrics desired
   replicas of the current arm's form, not pods matched by name. Accept a
   change only at least one scrape after onset, and require a quiescent
   count before onset. **Decision:** kube-state-metrics is a new platform
   component.
7. **Manual interventions** counted from out-of-band cluster writes (audit
   log or managedFields), so the criterion can fail.

### B. Platform, identical in every arm

- **Trigger parallelism 100** on the twin and collector Triggers, as the
  upstream use-case trees set it. This is ADR-0023's reversal trigger, and
  it removes the one-in-flight bottleneck. Recreate the Triggers, because
  the operator never updates an existing one.
- **CPU request = limit on twin pods** in both forms. Today microservice pods
  are BestEffort and Knative pods Burstable.
- **Scylla and Redis limits raised.** Redis is throttled for about 80 s in
  every run.
- **Global Knative autoscaler config:** target-burst-capacity 0, and a
  scale-down delay of at least 5 min. This must be global, vanilla
  included, and disclosed.
- **Stop recreating the EAC and forecaster around every run.**

### C. A workload that stresses the twins (**decision**: realism versus discrimination)

At native service cost, the shared store saturates before any twin does.
A positive control therefore needs **synthetic per-event work**, a
`WORK_MS` busy-spin on the loaded interface. Proposal from the workload
review, to be fixed by a pilot rather than taken as given:

- Load on parkingspot only, MQTT only (drop the duplicate k6 load). Base
  about 0.4 μ1, where μ1 is one replica's measured capacity. Bursts are a
  60 s ramp to 2 μ1, then 90 s at 4 μ1, three of them 420 s apart, in an
  1800 s window. T_d is 1 s on the loaded interface.
- **Degradation the platform can answer:** double `WORK_MS` for 240 s.
  Keep device-dropout only as a negative control, where every arm should
  tie.
- **H5 needs a low-duty-cycle scenario.** At 10-44 events/s, serverless
  costs more per event than always-on (+4-6% in the namespace, +6-13% at
  node level). Scale-to-zero pays only below about a 10% active fraction,
  with idle gaps of several minutes. Without such a scenario, H5's honest
  expectation is a tie at best.

### D. Controller

- **Act only on breaches a platform lever can fix:** weakest-instance
  timeliness at the interface's own T_d over 60 s, with at least 10
  observations. A reliability-only breach (a silent device) gets
  `NoAction("source-side")`. H4 is still scored on full ODTE.
- **Timers derived from the instrument, not from results:** a 60-90 s
  sustained-breach window, a 15-30 s period, and a revert dwell shorter
  than the run. The warm-up is now covered by the lead-in.
- **Switch ahead of known load.** A ~2 min cutover cannot react to a 30 s
  burst, so the predictive arm must act on the forecast. Today the forecast
  path is unreachable: it is gated to microservice mode, the burst guard is
  on whenever the publish rate is missing, its 50/s threshold is above the
  peak, and the forecaster ignores `?interface=`.
- **Revised after the rehearsal (05/10/2026,
  [ADR-0034](decisions/ADR-0034-warm-floor-and-when-to-switch.md)):** the
  serverless form gets its own lever, a warm floor (Knative `min-scale`)
  raised on breach and ahead of a forecast burst, and a twin switches to
  microservice only for steady load above one replica's capacity for 600 s
  or with the warm floor at its ceiling. The item above is superseded: a
  forecast now warms, it no longer switches. The rehearsal is re-run on all
  three arms before registration.
- **Re-run rehearsal (05/10/2026): the warm floor as realised harms the
  twin under load** (bring-up log). Each `minScale` change rolls a new
  Knative revision that starts at the floor and takes all traffic. Open,
  for the author: (a) patch the revision's PodAutoscaler instead of the
  template, if Knative 1.22 honours it without a rollout (unverified);
  (b) change the floor only while the twin is idle (ready pods at or below
  the floor), never under load; (c) withdraw the warm floor and keep
  ADR-0034's switch rule only. Plan v3 is not registered until this is
  settled and the rehearsal passes. **Settled 06/10/2026:** (a), as the
  Revision's own annotation rather than the PodAutoscaler's, which Knative
  1.22.1 overwrites
  ([ADR-0035](decisions/ADR-0035-warm-floor-on-the-revision.md)). If the
  next rehearsal fails on the warm floor, (c).
- **SetReplicas without pinning min = max, and add a scale-in rule.**
  Placement stays off until an edge tier exists. Also fix the bookkeeping:
  the unread cooldown key, the unbounded action history, and the staleness
  check, which uses query time rather than sample time.

### E. Statistics (plan version 3, committed before the first run)

- **Intersection-union** for every criterion naming several scenarios
  (implemented).
- **Fixed n per scenario, no adaptive rounds:** about 10 per arm in
  steady-ramp, 20 in burst, 25 in the degradation scenario. That is about
  290 runs, or 7 days. Use complete ABBA blocks and rotate scenarios within
  each day, because day-to-day drift explained 10-46% of residual variance.
- **Censored reaction time:** Gehan-type A12, with no-reaction runs tied at
  worst at a registered horizon, plus the reaction proportion with a Wilson
  interval. Add a placebo check: fixed-replica arms must show about zero
  reactions, or H2 is "not testable".
- **10000 resamples**, with the seed-stability check reported.
- **Manipulation checks**: under- versus over-provisioned must differ, or
  the affected criteria are "not testable" rather than pass or fail. Report
  controller actions at campaign level.
- Plan v3 gets new criterion IDs alongside v2's. Margins, thresholds,
  reference arms and the primary arm are unchanged.

### F. Pilot (positive control), not a reported scenario

A staircase at 0.5, 1, 2, 4 and 6 μ1, 120 s per step, 3 repetitions, on
under-provisioned, over-provisioned and vanilla only. It never tunes the
system under test. **It passes if** the one-replica knee is near μ1, the
eight-replica knee is above 6 μ1, the backlog is the loaded twin's own
queue, shared components stay under 60% of their limits, and the collector
and ingress queues stay empty. **It fails (no point running campaign 2) if**
the knees coincide, over-provisioned also breaches, a shared queue grows,
or the under/over-provisioned ODTE gap is below 0.3.

### G. Functional rehearsal (decided 05/10/2026, before it ran)

Campaign 1 failed unnoticed because nothing checked that the controller
acted. Before plan v3 is registered, `smart-city-1n-capacity-burst` runs
once each on `ours-rule`, `ours-predictive` and `keda-reactive-strongest`,
driven by `campaign.pilot --rehearsal`. It checks function only:

- each arm's controller (EAC, or KEDA for the baseline) observes the
  burst and acts, and every action it takes is applied;
- a switch to microservice completes, and its time is recorded against
  ADR-0033's 120 s horizon;
- the forecaster returns forecasts after the first burst
  (`ours-predictive`);
- desired replicas, the completion series and ODTE are recorded, so
  reaction time is computable.

**The rule, fixed before the first rehearsal run:** a rehearsal may fix
only a defect, something that does not do what its design or ADR says.
It may not change any threshold, rate, margin, timer, target, or the
scenario. Its runs are discarded, never analysed and never pooled with
campaign 2. "The controller acted but too late to help" is a finding to
report, not a defect to fix. Every defect fixed is recorded in the
bring-up log with the evidence that it was one.

## Interfaces between components (fixed 04/10/2026, ADR-0029)

These are the contracts the campaign 2 pieces are built against; change one
only together with every consumer.

- **Completion event** (emitted by every Smart City service, patch
  `ktwin-smart-cities-services-completion-and-work.patch`): CloudEvent type
  `ktwin.completion.<interface>`, `source` the twin instance, data `{}`,
  extensions `producedtime` and `completedtime` (RFC3339 with fractional
  seconds, UTC), `execmillis` (handler time including synthetic work, ms)
  and `originalid` (the real event's id). Emitted only for real events
  that were handled successfully.
- **Synthetic work**: the payload field `work_ms` (number, ms of CPU busy
  time per event), else the `WORK_MS` environment variable, else 0.
- **Collector**: one Trigger per measured interface on type
  `ktwin.completion.<interface>`, annotation
  `rabbitmq.eventing.knative.dev/parallelism: "100"`. Observation
  o = completedtime - producedtime, in seconds. Metric names unchanged
  (`ktwin_odte`, `ktwin_timeliness`, `ktwin_reliability`,
  `ktwin_availability` per `twin_interface`/`twin_instance`/`direction`;
  `ktwin_observation_seconds` histogram with a bucket at every interface's
  T_d, extended to 600 s). A configured instance whose window is empty
  scores R = 0, not "no series". Window length from config (campaign 2:
  60 s).
- **Run-record metrics, campaign 2** (units in the name):
  `e2e_latency_ms_p50/p95/p99` (completion histogram);
  `ingress_latency_ms_p95` (k6, only when HTTP load exists);
  `processed_rate_hz` (completions per second over the trimmed window);
  `completion_ratio` (completions / events published to measured
  interfaces); `twin_cpu_seconds` (twin containers, queue-proxy,
  per-interface dispatchers, Knative/Kourier/KEDA/operator, EAC and
  forecaster) and `node_cpu_seconds`; `twin_cpu_seconds_per_event`;
  `odte_ge_target_fraction` (completion-based ODTE, mean of per-interface
  fractions) and `odte_ge_target_fraction_weakest_instance`;
  `reaction_time_s` with `reaction_censored` (0/1) at a per-scenario horizon;
  `manual_interventions` (out-of-band writes, from managedFields). Per-queue
  depth and per-instance series go in `fidelity`.
- **kube-state-metrics**: `kube_deployment_spec_replicas`,
  `kube_deployment_status_replicas_ready`, `kube_pod_labels` (allowlisting
  `serving.knative.dev/service`, `ktwin/twin-interface`, `app`) and
  `kube_pod_container_resource_requests`/`_limits`.
- **Publisher output**: besides its existing lines, the Smart City
  publisher prints one `PUBLISHED <interface> <count>` line per interface
  at exit, which is the denominator of `completion_ratio`.
- **Campaign 2 scenario IDs**: `smart-city-1n-capacity-pilot` (staircase,
  calibration only, never reported), `smart-city-1n-capacity-burst`,
  `smart-city-1n-work-degradation`, `smart-city-1n-low-duty` (H5) and
  `smart-city-1n-dropout-control` (the negative control; campaign 1's
  `smart-city-1n-device-dropout` stays unchanged so campaign 1 remains
  reproducible). Load and
  `work_ms` go on `ngsi-ld-city-parkingspot` only, over MQTT; no k6 load.
  `ScenarioDef` gains an optional `reaction_horizon_seconds`, the censoring
  horizon for reaction time.
- **Controller input**: weakest-instance timeliness per interface at its
  own T_d over 60 s, from `ktwin_observation_seconds_bucket{le="<T_d>"}`
  and `_count`, with at least 10 observations.

## Campaign 1 reporting

- Registered verdicts unchanged. ADR-0028 (H3) is deviation 1.
- **Deviation 2 (to record):** the stratified re-analysis of H1 cost and H5
  CPU, both verdicts reported, with the seed instability printed.
- H1 latency is reported as "ingress latency; end-to-end not measured", and
  H1 throughput and H4 as "not measured", with the reasons above.
- Campaign 1 is never pooled with campaign 2: the instrument changes what
  H4 means.

## What would look like moving the goalposts

Changing a margin or threshold, moving to 90% intervals, swapping a
reference or the primary arm, dropping burst from H5, demoting H4 or H5 to
exploratory, choosing pooled or intersection-union per criterion, or
picking an ODTE variant by which arms separated in campaign 1. None of
these is proposed.

## Honest expectations

- **H4 becomes testable,** and is winnable only if the pilot shows the
  platform matters and the controller acts on timeliness ahead of load.
- **H5 is likely a tie at steady load,** and is winnable only in the
  low-duty-cycle scenario.
- **H2's reaction-time criterion needs a true A12 of about 0.75** to be
  decided at n = 30 per arm per scenario.
- **The instrument and workload changes are the substance of campaign 2.**
  The thesis should say so plainly, rather than present campaign 2 as a
  re-run.

## Order and effort

1. Decisions above (author, supervisor).
2. Instrument (A), platform (B), workload (C), controller (D): about
   2 weeks with tests.
3. Deploy to the measurement machine and run the pilot (F): about 1 day.
4. Pre-register plan v3 (E) at a commit, before the first campaign run.
5. Campaign 2: about 7 days of machine time.

## Next, on the measurement machine (05/10/2026)

Built offline and committed; each step below changes the machine, so it
waits for the author's go-ahead:

1. Rebuild the images: every Smart City service (both upstream patches,
   nil-graph then completion-and-work), the operator (patches 0001-0007),
   and the EAC, forecaster and collector. Import them into the k3d nodes.
2. Re-apply the TwinInterface CRD from the fork's `config/crd`, then the
   rebuilt operator. Patch 0007 adds `spec.service.resources`, which the old
   structural schema would silently drop.
3. Confirm kube-state-metrics v2.19.1's image through the VPN
   (`docker manifest inspect`), then `kubectl apply -k
   src/manifests/platform/kube-state-metrics`. Apply the Knative
   `config-autoscaler`, Scylla and Redis changes.
4. Run the capacity pilot (`smart-city-1n-capacity-pilot`, fixed-replica arms
   and vanilla only, never the system under test). Measure μ1, replace the
   placeholder rates, `work_ms` and `capacity_hz`, and check the pass
   conditions in §F.
5. Decide the forecaster's season length from the scenario's declared burst
   spacing (disclosed), register plan v3 at a commit (done 24/10/2026), and
   launch with `experiments/campaign/campaign2-seed24102026.conf`. Expect about 10 days of
   machine time (ADR-0031).

Open items found while building, to settle before registration:

- **First pilot, 05/10/2026: instrument defect found, pilot to be re-run.**
  The synthetic work spun on wall-clock time, so it cost less CPU under load,
  and related events routed for aggregation paid it too. Fixed with the KEDA
  signal, drain target, floor and keep-alive items below in
  [ADR-0032](decisions/ADR-0032-synthetic-work-cpu-time-and-arm-signals.md)
  (services patch, operator patch `0008`). Rebuilt, deployed and re-run the
  same day: the pilot passed every section F condition, μ1 = 14.7/s, and the
  placeholders are replaced (rates, `capacity_hz`, `queueLengthTarget` 29;
  [bring-up-log.md](bring-up-log.md)).
- **KEDA sees only ready messages:** settled, verified in KEDA v2.20.1's
  source; the queue-length trigger now reads the management API (ADR-0032).
- **H5 low-duty and scale-to-zero: checked, no change.** An audit claimed
  the loaded interface's own cadence kept it warm in the gaps. It does not:
  the publisher leaves the parking spot out of the cadence schedule
  (`due_instances`), so at `idle_rate_hz` 0 it receives nothing between
  bursts, and with the 60 s stable window plus the 5 min scale-down delay it
  should reach zero about 6 min into each 10 min gap. The re-run pilot does
  not cover this; check desired replicas in the first low-duty run.
  Streetlight and device keep their own 10 s cadence and their own pods.
- **The serverless pod stays Burstable.** Knative's queue-proxy sidecar takes
  its resources from `config-deployment`, a global setting outside patch
  0007, and the trigger dispatchers keep their defaults. Decide whether to
  set them before the pilot. **Decided 24/10/2026, at registration: left at
  their defaults.** The pilot passed with them, and changing them now would
  invalidate the calibration it produced. Reported as a limitation.
- **The forecaster's season length:** settled in
  [ADR-0033](decisions/ADR-0033-forecaster-within-run.md): seasonal naive, 28
  steps (the declared 420 s spacing, supplied and disclosed), 120 s horizon.

