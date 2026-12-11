# Campaign 4: findings to act on

> Part of the [thesis documentation](README.md). Builds on [campaign-3-plan.md](campaign-3-plan.md) and the 06/11/2026 entries of [bring-up-log.md](bring-up-log.md). Input to campaign 4's ADRs and plan v5; not itself a decision.

**Status, 07/11/2026 (evening): ADR-0038 and ADR-0039 written; the code changes for items 3-6, 14, 16, 17, 19, 26, 27, 30, 31, 33, 46, 47, 51, 58, 59, 62 and the manuscript items 54-55 are implemented offline and merged (bring-up log, 07/11/2026). Nothing deployed; scenario, plan v5 and pilots not started.** Investigation: sections A to G, then H to M. The
supervisor approved a campaign 4 with three changes: switch only on an ODTE
breach, a smaller KEDA queue target, and a scenario where serverless
genuinely struggles. Before designing it, the controller, the microservice
path, the serverless side and the measurement were audited (read-only, code
plus the campaign 3 records and the 06/11/2026 diagnostic run in
`experiments/runs/c3-diag-20261106/`). Everything below was designed **after
reading campaigns 2 and 3** and must be disclosed as such. Nothing here is a
result; figures from the diagnostic run are single exploratory runs.

Marked **[verified]** where checked against code, records or the live
cluster on 07/11/2026; otherwise a reading still to confirm.

## A. Serverless configuration: decide first

1. **Knative concurrency target is 1** [verified, live cluster]. The
   parking-spot Twin Interface carries `autoScaling.target: 1`,
   `metric: concurrency`, `maxScale: 20`; the Knative default target is 100.
   With the dispatcher sending up to 100 requests in flight (Trigger
   parallelism 100), Knative scales towards 20 pods at low utilisation. This
   is why vanilla held 20 pods in campaign 3, and it decides whether a
   capped-CPU scenario is fair. It comes from the upstream Smart City demo
   specification [verified 07/11/2026: `ktwin-smart-cities-dtd` at dd4d55b sets
   `target: 1` on all six interfaces], while the KTWIN paper's own experiments
   used 5 (item 42). Campaign 4 needs one declared
   rule for Knative's target, argued before data (for example the same
   utilisation target as the microservice form, item 15), applied to every
   serverless arm.
2. **`scale-down-delay: 5m`** [verified] is this thesis's own setting
   (`knative-config-patches.yaml`), not Knative's default (0). Any scenario
   that depends on Knative holding pods must also hold under the default.

## B. Controller (EAC)

3. **The controller cannot see the backlog** [verified]. `analyse.py`
   uses `messages_ready` only; with parallelism 100 the backlog sits in
   unacked messages, so `load_high`, the queue trend, the drain estimate and
   the backlog arm of `platform_breaching` never fire, and a platform-caused
   shortfall is labelled source-side. Fix: ready + unacked, with a test.
4. **Sizing aims at 100% utilisation** [verified]. The release guard keeps a
   floor only while `ceil(arrivals / capacity)` exceeds it (`plan.py`), so it
   releases 3 to 2 at utilisation 1 and the breach returns.
   `SetReplicas` = 5 in 15 of 20 campaign 3 `ours-rule` runs, 3 in the other
   5: ADR-0037 did not remove the flapping. Fix: size every floor as
   `ceil(arrivals / (capacity x rho*))` with one declared rho* (item 15).
5. **A switch does not size the form it switches to** [verified].
   `execute.py` patches only `executionMode`; the microservice form takes the
   full load at the cutover floor of 1, and `SetReplicas` cannot help until
   after cutover. Fix: `SwitchMode` carries a replica floor; the operator
   renders it and gates cutover on readyReplicas reaching it (operator patch).
6. **"Switch on ODTE breach" as the code stands would act about 10 minutes
   late or never** [verified]. The breach path also requires the warm floor
   at its ceiling (10), which climbs one step per 60 s cooldown; raising it
   does nothing while Knative already runs more pods; the EAC ceiling (10)
   differs from Knative's (20). Fix: define "serverless exhausted" from
   observed state (running pods at maxScale, pending or unschedulable pods,
   quota rejections) and switch on a sustained platform breach plus
   exhaustion.
7. **ODTE gives no early warning.** A 300 s window that saturates at 1.0
   while p95 is far below T_d. Use the 60 s control timeliness and a leading
   indicator (arrivals / (pods x capacity)), not ODTE alone.
8. **Low-rate twins are invisible to the controller.** Control timeliness
   needs at least 10 observations per instance per 60 s. Needed for any
   cold-start scenario.
9. **The revert is slow and cold.** It needs ODTE = 1.0 for 300 s plus a
   600 s dwell, and cuts back to a cold revision. Pre-warm the serverless form
   before cutting back.
10. **Staleness is checked against the Prometheus evaluation timestamp**,
    which is always fresh; a stuck gauge would look current. Unverified live.
11. **The predictive arm adds nothing under sustained load** (it only moves
    warm floors). Its useful role would be sizing the cutover floor (item 5).

## C. Microservice path and cutover (operator, services)

12. **The dispatcher restarts at every mode switch** [verified 07/11/2026:
    the parking-spot dispatcher has exactly two pod templates, one with
    `SUBSCRIBER` pointing at the Knative Service and one at the
    `-microservice` Service, reused alternately up to revisions 503/504]. The
    parking-spot dispatcher Deployment carries the subscriber URI in its
    `SUBSCRIBER` environment variable and is at revision 504, so a subscriber
    change rolls the pod and returns its prefetched messages to the queue.
    Probable cause of the cutover backlog and the 16 s p95 spike; confirm in a
    pilot. Not obviously avoidable; it must at least be measured and
    disclosed.
13. **Cutover is a single step to one replica**; the old Knative form sits
    idle through the 120 s grace (no traffic sharing), then the HPA bursts
    (7 replicas in the diagnostic run) and holds for its default 300 s
    scale-down window. Fixed by item 5.
14. **No readiness probe** on the rendered microservice Deployment (likely;
    the service loads its graph before listening), so a pod reads Ready
    before it can serve. Knative's queue-proxy probes by default. Fix: a TCP
    readiness probe on the service port.
15. **Queue target, sized in advance**: one utilisation target rho* = 0.70
    (Knative's own default target utilisation), capacity 14.7/s per replica
    (calibration pilot). KEDA primary trigger `MessageRate` at
    rho* x capacity = 10.3/s per replica; backlog guard `QueueLength` 2
    (mean number in system at rho*, processor sharing). Same rho* in the
    EAC, the fixed-replica arms and any KEDA baseline. Pilot checks replica
    counts only, never latency. Check first that the queue's publish rate does
    not include related interfaces' events (`GetRelationshipBrokerBindings`).
16. **No graceful shutdown** [verified]. The twin server is
    `logger.Fatal(srv.ListenAndServe())`; scale-down kills in-flight requests,
    which are redelivered. Knative's queue-proxy drains first. Fix:
    `srv.Shutdown` on SIGTERM plus a short preStop; same code in both forms.
17. **HPA behaviour cannot be set**: the ScaledObject spec has no `advanced`
    field and the operator overwrites the spec each reconcile. Add it and
    render a scale-down policy mirroring the serverless side.
18. Speculative: the HPA syncs every 15 s against Knative's 2 s; 250m CPU
    limits throttle in bursts (check `container_cpu_cfs_throttled_periods_total`
    and GOMAXPROCS); `keda-reactive-strongest` shares the deadline-sized
    target.

## D. Reference arms

19. **`all-microservice` is pinned at utilisation 1** [verified]: 2 replicas
    x 14.7/s against 29.4/s. Size it with rho* (3 replicas) and report its
    reserved cost.
20. Consider a `vanilla-warm` arm (min-scale 1) for any cold-start scenario,
    so the claim is about cost, not about a strawman.

## E. Scenario

21. **Recommended: a shared, capped CPU budget** with staggered sustained
    load on 2 to 3 interfaces (for example a `ResourceQuota` on
    `requests.cpu`), identical in every arm, `maxScale` = `maxReplicaCount`.
    Realistic for an edge node. Depends on item 1: under target 1, Knative
    wastes the budget by configuration, which would be a strawman. Needs
    request = limit on more interfaces, per-interface calibration, and a note
    that the dual-run cutover itself needs spare quota.
22. **Second, smaller: sparse latency-critical twins that scale to zero**
    (Poisson gaps longer than Knative's ~6.5 min to zero, T_d 1 s declared
    from the use case). Framed on cost against `vanilla-warm`. Needs item 8 and
    an instrument that handles windows with no expected events.
23. **Ruled out by existing data**: a tighter T_d, more neighbourhoods,
    network delay, larger work per event. Each affects both forms equally here.
24. **Negative control**: re-run campaign 3's scenario under the new rule;
    expect no switch and non-inferiority to vanilla.
25. **Honest pilot**: an ADR fixing parameters and gate first; run the
    reference arm only; gate on the reference falling below target with quota
    rejections seen; at most one declared escalation; never read the hybrid's
    result before registration.

## F. Measurement

26. **`manual_interventions` still counts the platform** [verified]:
    `AUTOMATED_MANAGERS` lacks `k3s`, and the EAC writes as `Python-urllib`
    (no `fieldManager`). Fix: `fieldManager=eac`, exclude status
    subresource writes and `k3s`, log raw entries.
27. **Pod-seconds were promised and never collected** [verified: ADR-0017,
    evaluation.md]. Add per-interface pod-seconds, requested CPU-seconds and
    memory (requested and used) from kube-state-metrics. A correction, not a
    post-hoc metric; it is where a hybrid could legitimately win.
28. **H4 is diluted**: the mean over three interfaces and the whole window
    shrinks the loaded interface's gap about threefold. Register the primary
    on the loaded (or weakest) interface in the stress phase.
29. **H5 decides a 2% difference as "large"** (A12 ignores magnitude). Decide
    on a ratio of medians with a practical margin; also record overhead per
    event (twin CPU minus synthetic work).
30. **Latency buckets are coarse** (0.1, 0.2, 0.5, 1, 2 s): campaign 3's 8.56
    ratio could lie anywhere from about 2.5 to 10. Add edges at 0.075, 0.15,
    0.3, 0.75, 1.5, 3 s.
31. **Queue depth records ready messages only**; record ready and unacked.
32. **RabbitMQ CPU is not counted** (KEDA polls its management API).
33. **Record per run**: EAC actions with time, kind, interface, reason and
    triggering value; commanded and observed mode times; cutover start and
    end; desired and ready replicas per Deployment and Revision; Knative pod
    count; EAC floor series; per-phase latency, ODTE and CPU; per-container
    CPU and memory; cold starts; the KEDA and Knative scaling settings in
    force. The rehearsal pilot already collects most series.
34. `mode_changes` showed spec and observed mode within 2 s of the switch, so
    the observed field may not mean "cutover complete"; check before using it
    for timing.

## G. Statistical plan v5

35. Fixed n of 15 to 20 per arm in ABBA blocks, derived from campaign 3's
    variance, never from effect sizes; no adaptive rounds.
36. Manipulation checks: the reference arm breaches target in the stress
    phase; every switch's logged reason is a breach. Keep 1.5x latency and
    1.05 completion margins; register pod-seconds (1.10, as ADR-0017 promised).
37. Legitimate corrections: items 3, 4, 5, 14, 16, 26, 27, 30, 31, 33.
    Legitimate if registered first and disclosed: 1, 15, 19, 28, 29.
    Inadmissible: excluding the cutover from the window, or re-scoring
    campaigns 2 or 3 with any of this.

## Still to check on the measurement machine

- where `autoScaling.target: 1` comes from, and Knative's panic-mode events
  in campaign 3;
- whether the dispatcher actually rolls at a switch (ReplicaSet history,
  logs around cutover);
- the microservice pod's readiness and its Ready time against the
  service's "startup load done" log;
- HPA events at cutover; CPU throttling in both forms;
- whether the parking-spot queue's publish rate includes related
  interfaces' events;
- how Knative and KEDA behave under quota rejection.

## H. Second round (07/11/2026): the analytic model

An exploratory queueing and fluid model (scratch scripts, not committed;
inputs from the records and config only) predicts that **the execution mode
itself does not help at steady load**: CPU per event is the same in both
forms (campaign 3 medians agree), and their latency and pod counts differ
only through settings either side can copy (per-replica target, how long
pods are held, replica floor). The hybrid can win only in transients
(staggered load under a shared budget, idle gaps) and on reserved capacity.
This is a contribution that does not depend on winning a campaign.

38. **Expect H1 latency to fail in campaign 4 even after the fixes**: at
    rho* = 0.7 a replica adds about S/(1-rho*) of queueing, several times
    vanilla's p95. Register ODTE / within-T_d non-inferiority and pod-seconds
    as primary; keep p95 exploratory.
39. **Use one per-replica target for both forms** (x* = rho*/(1-rho*), about 2
    requests in flight): KEDA's queue target and Knative's concurrency target.
    Otherwise any separation comes from configuration.
40. **Unexplained: Knative at 2 ready pods stayed fast where the microservice
    form at 2 pods queued**, with identical CPU (250m) per pod [verified].
    Candidate: Kourier/Envoy balancing per request across pods against
    kube-proxy's random split (the activator is out of the path,
    `target-burst-capacity: 0`). Unverified; if it holds, serverless keeps a
    latency advantage under a tight budget.
41. **Rewrite the switch rule from the model**: switch only when serverless is
    observed exhausted for two control periods, the microservice form at
    rho* meets T_d, its floor fits the free budget, and the forecast dwell
    exceeds the switch cost divided by the reserved-capacity saving; never on
    rate alone. Separation scenario: two calibrated twins at 29.4/s, budget
    1.75 to 2 cores, second step 30 s after the first, scale-down-delay 0;
    the reference-only pilot gates on quota rejections.

## I. Second round: literature

42. **KTWIN's own paper used concurrency target 5** [verified,
    `wermann2024ktwin`], not 1; trace where 1 comes from and derive the
    target by rule (item 39).
43. **A principled switching precedent exists**: LIBRA (`libra2021`)
    switches at the cost-indifference arrival rate, caps long-running
    utilisation at 80% and re-decides every three cold-start times. Adopt the
    break-even framing on reserved resources; cite LIBRA's base/burst split
    as the main alternative to an all-or-nothing switch.
44. **The literature finds serverless losing on cost at high utilisation,
    not on latency** (`copik2021sebs`, `kica2023serverless`). Campaigns 2 and
    3 measured neither, which explains their nulls and supports item 27.
45. **The ~10x serverless penalty the thesis cites is confounded**
    (`bellavista2024exploiting`: different languages, frameworks and
    storage per form); say so in Background. Add an SLO-violation rate
    (share of events over T_d) and allocated-resource cost
    (`hybridclouds2024orchestrating`). No published system was found that
    switches one workload between the two forms at runtime: a novelty
    point for the contribution.

## J. Second round: defects that could corrupt campaign 4

46. **`eac_actions` misses the first action of each kind** [records agree:
    SwitchMode counts about 1 where the gauge shows 2]. Counter series
    appear on first increment and `increase()` uses that as baseline. Same
    for the collector's per-instance histograms and for pods created mid
    window. Fix: initialise every series at 0 on start.
47. **`increase()` extrapolation over-counts completions** (completion ratio
    about 1.005 in every campaign 3 arm). Equal across arms, so no verdict
    changes; use raw edge samples in campaign 4.
48. **ODTE cannot see lost or backlogged events on the loaded interface**:
    its expected period (30 s) is far below the offered rate, so reliability
    is capped at 1. Under a quota, rejected events would be invisible to H4
    and the EAC. Fix: expected count from the publisher schedule.
49. **A dip at the lead-in to window handover** in 37 of 60 campaign 3 runs
    (one lost low-rate update). Noise, not bias; use one publisher process.
50. Suspected: completion messages are fire-and-forget (no retry), so pods
    killed at scale-down lose completions; this falls hardest on
    `ours-rule`.
51. Suspected: EAC replica bounds survive an arm switch if a run ends in
    microservice mode; `apply.sh` resets warm floors before stopping the old
    EAC. Not triggered in campaigns 2 or 3.
52. Latency drifted upward during campaign 3's first 14 hours in every arm;
    ABBA balances it. Add a fixed reference probe per run.
53. **Disclosure for the Results chapter**: campaign 3's H4 FAIL (bound
    0.0214 against 0.02) rests on reliability dips on low-rate interfaces
    (50 in `ours-rule`, 4 in vanilla) that the instrument cannot attribute
    to platform loss or to lost completion messages (item 50). It is
    reported as registered; re-scoring is inadmissible (item 37).

## K. Second round: the manuscript (examiner review)

54. **Would fail**: the abstract (`frontmatter.tex`) and conclusion still say
    no campaign has run [verified]; chapter 4 describes an ODTE-driven switch
    while the tested switch was load-triggered [verified]; the Results draft
    marker and any AI-use statement the university requires.
55. **Major**: RQ1 evidence (`make odte-validate`) not reported in chapter 8;
    RQ3 and RQ4 unanswered (demote placement and edge to future work);
    chapter 7 describes methods not used (adaptive repetition, Mann-Whitney,
    trace replay, five neighbourhoods); chapter 9 lacks the threats listed in
    the review (designed-after-results campaigns, single machine, k3d, one
    loaded interface, target 1, developer as experimenter, bootstrap seeds)
    and claims a null-service baseline and offline forecaster training that
    did not happen; stale facts (four merge patches, eight operator patches,
    microservice form can scale to zero); the count of ODTE forms differs
    between chapters.
56. **Minor**: no figures at all; no appendix; chapter balance.

## L. Second round: plan and timeline

57. Work packages WP0 to WP11, about 11 development days plus about 6.5
    machine days (campaign 3 runs took about 62 min each, start to start).
    Starting 09/11/2026, campaign 4 completes around 05/12 to 08/12, inside
    M3 (results frozen, 15/12/2026). Decision points: plan v5 not registered
    by 27/11 cuts the negative control to 5 runs per arm; not registered by
    04/12 means no campaign 4. A reference-only pilot that cannot stress
    serverless under a fair configuration stops campaign 4 and is itself
    reported. The write-up can start now.

## M. Third round (07/11/2026): alternative designs, other twins, live checks

58. **The operator README is wrong about the dual-run** [verified]: §3 says
    both forms consume from the same queue during the dual-run, but the
    single Trigger's subscriber follows `status.observedExecutionMode`, so
    the new form receives nothing until cutover and then everything at once.
    Correct the README; it strengthens item 5.
59. **A "tuned serverless" comparator arm** (min-scale sized by rho*, the
    same per-replica target x*, no switch) is cheap (about 1 to 2 days, mostly
    existing `SetWarmFloor` machinery) and is the test that decides RQ2
    honestly: if the switching hybrid cannot beat it, that is the answer.
    Recommended for campaign 4 as a registered arm (supersedes item 20's
    `vanilla-warm`).
60. **Base plus burst (LIBRA-style) is the strongest design on paper but too
    big for campaign 4**: a true overflow without duplicates needs competing
    consumers with RabbitMQ consumer priorities on the one Trigger queue
    (second dispatcher, patched or custom consumer), about 8 to 10 days, high
    risk. Two Triggers on one filter duplicate every event [verified via
    campaign 1's collector]. Future work, or a non-confirmatory demonstration
    with its own ADR.
61. Rejected: a stable endpoint across forms (fragile, gives up Kourier's
    balancing), per-instance placement (Trigger filters are immutable),
    per-process caching (changes the twin), keep-alive only for microservice
    (unequal code), batching (new consumer), pre-emptive switching from a
    supplied schedule (an advantage the reactive arms lack; exploratory only).
62. **Cold-start measurement has survivor bias** [verified,
    `live.py` `cold_start_to_serving`]: it lists pods with `kubectl get pods`
    after the window, so pods created and removed inside the window are never
    seen, and the number of pod starts is never recorded. Fix: pod creation
    and readiness from kube-state-metrics (`kube_pod_created`,
    `kube_pod_status_ready`), giving per-interface churn and pod-seconds
    (item 27). Report churn under both scale-down-delay settings (item 2).
63. **A real I/O-bound twin without synthetic work** exists: streetlight
    (completions already flow, T_d 1 s) loaded with no `work_ms`; off-street
    parking does a read-modify-write per command against the event store but
    emits no completions, so it has never been measured. Generalising the
    publisher's extra-load identities and a small, form-neutral services
    patch for command completions make both measurable (about 1 to 1.5 days).
    Addresses the "15 ms CPU spin is not a twin" validity threat; expect a
    tie.
64. **Shared event store as a confounder**: streetlight, device and
    off-street parking all call the one `event-store` Knative Service
    (Scylla), which the EAC cannot switch. Pre-register event-store latency
    and request rate as a covariate in any multi-interface scenario (item
    21).
65. The manufacturing twin, city-pole and neighbourhood offer no cheap
    advantage: the manufacturing twin has no service or publisher and
    ADR-0007 bars it from baseline comparisons; pole and neighbourhood only
    route and skip events in the one-neighbourhood slice; DT->PT needs a
    device-side echo subscriber and reduces to item 22.
66. **No twin in the repo has a heavy start-up or stateful profile that would
    not have to be invented** (the only state is the graph, one GET per
    process). This supports the analytic model (section H) and should be said
    plainly in the thesis.
