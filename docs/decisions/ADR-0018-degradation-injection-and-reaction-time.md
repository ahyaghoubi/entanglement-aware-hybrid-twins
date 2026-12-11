# ADR-0018: Degradation is injected at the layer it models, and reaction time is read off pod count

Date: 13/09/2026 · Status: accepted

## Context

[evaluation.md](../evaluation.md#workload--use-case) has always required
"controlled degradation events (network latency/loss, device drop-out) to
exercise ODTE and adaptability". Two injectors were *defined* for that in
[`experiments/scenarios/degradation-injectors.json`](../../experiments/scenarios/degradation-injectors.json),
`matrix.py` loaded and cross-referenced them, and two scenarios in the run
matrix named them — but **nothing ever executed one**. The definitions were
documentation.

That left three things broken, in increasing order of seriousness.

1. `reaction_time`, a **confirmatory** pre-registered metric
   (`H2-reaction-time-beats-strongest-reactive`), had no injection instant to
   measure a reaction against, and was correctly recorded as unavailable.
2. `smart-city-5n-device-dropout` — the only non-contingent degradation
   scenario, and the one **H4's own criteria name** — would have run as an
   ordinary steady-load run. Every metric would have been collected, every
   fidelity monitor would have passed, and the run record would have been
   indistinguishable from a valid one. The scenario would have measured
   nothing and said nothing about it.
3. Four of the twelve pre-registered criteria name a degradation scenario.

Implementing them surfaced a fourth problem that had to be solved first.
`run_one` ran the load commands **sequentially** — `[runner.run(cmd) for cmd
in load_commands]` — so a scenario with an HTTP and a queue generator ran
900 s of k6, *then* 900 s of emqtt-bench, with a measurement window covering
both and the two loads never coinciding. A device-dropout injector firing
300 s after the window opened would have fired while no device was
publishing at all, and done nothing.

## Decision

### 1. The measurement window is one concurrent load phase; the cross-check is outside it

Primary generators (HTTP and queue) run **concurrently**, and the run's
window is exactly that phase. The wrk2 cross-check runs **after** the window
closes, with its own exit codes recorded separately.

The cross-check is deliberately not concurrent: it offers its own load at the
same rate, so running it alongside k6 would double the offered rate and
measure a scenario nobody registered. Leaving it inside the window instead
would put a second generator's load inside every range query.

### 2. Each injector acts at the layer it models, and reports its own instant

A degradation is only meaningful if it happens where the thing being degraded
lives, so there is no single injection mechanism:

- **`device_dropout` is injected in the publisher itself.** The queue
  generator is split into two concurrent shards — a retained shard at
  `1 - f` of the rate and a droppable shard at `f`, publishing as disjoint
  device instances (`--startnumber`, so client ids and topics both shift).
  The droppable shard stops publishing for the injection window and resumes
  abruptly, which is the definition verbatim. It prints the instant it
  actually stopped, and the harness reads that.
- **`netem` is injected on the link.** `calibrate.sh --yes --no-measure`
  applies the qdisc and `--yes --teardown` removes it, fired from a timer
  thread while the load runs. The instant is when `tc` returned.

**Each injector's instant comes from whoever actually knows it**, and the run
record says which. A harness-side timer does not know when publishing
actually ceased; the publisher does. `tc`'s return does bound when shaping
began; nothing else does.

### 3. Reaction time is the first observed change in workload pod count

`reaction_time` is measured as the interval from the injection onset to the
**first change in the number of twin-workload pods**, read from a Prometheus
range query over cAdvisor.

The binding constraint is that the criterion compares `ours-predictive`
against `keda-reactive-strongest`, and **the reference arm has no EAC at
all** — `apply.sh` removes it. So `eac_actions_total` and
`eac_execution_mode`, which would otherwise be the obvious and far more
precise sources, cannot be the metric: they do not exist for half the
comparison. The observable has to be something both arms produce, and the
only thing both a forecasting controller and a queue-length autoscaler
ultimately do is change how much is running.

Pod count covers every lever in play — KEDA scale-out, KEDA scale-in, EAC
`SetReplicas`, and an EAC mode switch (which starts the target form's pods) —
in one series, in both directions.

Three consequences are stated rather than buried:

- **Resolution is the scrape interval** (15 s), so this cannot resolve a
  reaction finer than that. Reaction times here are expected in tens of
  seconds, against KEDA's own 30 s default polling interval, so the
  measurement is coarse but not degenerate. It is stated in the
  measurement's own provenance string.
- **Pods are selected by name, not by label**, because cAdvisor series carry
  only `namespace`/`pod`/`container` — the workload labels this codebase
  would rather match on are not there. Verified live: the naive
  `pod=~"<interface>-.*"` also matches each interface's permanent
  `-dispatcher-` Deployment, which is 6 of 8 matching pods, so the selector
  excludes them explicitly.
- **No reaction is recorded as unavailable, not as the window length.**
  Writing `window_end - onset` would present a censored observation as a
  measurement, and it would be the largest value in the sample every time —
  systematically flattering whichever arm reacted least. A run in which
  nothing changed says so.

### 4. A degradation run whose injection did not happen is invalid

A new fidelity monitor, `degradation_injected`, fails a `kind ==
"degradation"` run whose injector did not fire. This is the monitor that
stops problem 2 above from recurring silently, and it uses the exclusion rule
already registered in [pre-registration.md](../pre-registration.md): a run is
excluded if and only if a fidelity monitor marked it invalid. No new
exclusion rule is introduced, and none is needed.

## Consequences

- `reaction_time` is collectable, so every pre-registered metric now has an
  evidence path. `missing_expected` in the pre-registration gap test is empty.
- The degradation scenarios do something. H2 and H4's criteria that name them
  can actually be decided.
- A run's measurement window is now shorter and its load is what the scenario
  describes. Any timing from before this change is not comparable with any
  timing after it — which costs nothing, because no measurement exists
  ([ADR-0015](ADR-0015-where-the-campaign-runs.md)).
- The device-dropout shard's flags (`--startnumber`) share the existing
  `invoke.sh` caveat: **no `emqtt_bench` binary has ever been available in
  any environment this repository has been developed in**, so the flag names
  are taken from its documented `pub` options and are unverified against a
  real binary. The blackout scheduling itself is host-side bash and python3,
  and *is* exercised for real against a stub publisher.
- `tc` is likewise unavailable here, so the netem injector's commands are
  verified by construction and by what the harness records having attempted,
  never by a qdisc actually existing.

## Reversal trigger

**Replace the pod-count observable the moment a better arm-neutral one
exists.** If `kube-state-metrics` is deployed (giving
`kube_deployment_status_replicas` and the Knative equivalent at the API's own
resolution rather than cAdvisor's), or if the reference arm gains any
component that timestamps its own adaptation decisions, switch to that and
record the change. If the switch happens **after** any measurement exists, it
is a recorded deviation under
[pre-registration.md](../pre-registration.md)'s Deviations section, with both
verdicts reported — not an edit.

Separately: if a real campaign shows pod count changing continuously under
load for reasons unrelated to the injection (Knative churning replicas at
steady state), the observable is not discriminating and must be replaced by
one keyed to the *commanded* state rather than the observed one, accepting
that the reference arm would then need its own source.

## Related

- [ADR-0010](ADR-0010-edge-emulation-confirmed.md) — the netem profile and
  the calibration this injector reuses.
- [ADR-0011](ADR-0011-rule-based-core-predictive-extension.md) — why the
  reaction-time criterion is `ours-predictive` against KEDA's strongest
  built-in policy, which is what forces an arm-neutral observable.
- [ADR-0016](ADR-0016-live-collection-and-unmeasured-inputs.md) — why "no
  reaction observed" is an absent metric rather than a zero or a ceiling.
- [ADR-0017](ADR-0017-h1-latency-margin.md) — the pre-registered plan these
  criteria belong to.
