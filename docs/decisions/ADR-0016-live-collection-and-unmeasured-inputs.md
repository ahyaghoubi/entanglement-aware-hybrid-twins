# ADR-0016: What a real run collects, and what "unavailable" means

Date: 12/09/2026 · Status: **accepted**

## Context

Until 12/09/2026 the campaign harness could expand a run matrix, preflight a
machine, generate load-command argv, evaluate fidelity and write a
schema-conformant run record — but its collection step, for anything other
than a `--dry-run`, raised `NotImplementedError`. Every number the harness
had ever produced was synthetic and labelled so
([`harness/__init__.py`](../../experiments/harness/__init__.py)).

Wiring that step up forced a question the dry-run path never had to answer,
because a seeded RNG can always produce a value: **what does a run record
say about a metric that could not be read at all?**

The question is not hypothetical, and it is not confined to this laptop. On
the live k3d cluster as of 12/09/2026, Prometheus scraped exactly two
targets — the ODTE Collector and the forecaster. There was no cAdvisor
scrape, so `container_cpu_usage_seconds_total` did not exist; no RabbitMQ
exporter, so queue depth did not exist; no host cpusets, so the
generator-versus-SUT CPU comparison had nothing to compare. Several of those
gaps are closed by this same change
([`platform/prometheus/`](../../src/manifests/platform/prometheus/)); the
thermal-throttle counter on macOS is not closable at all, and on the eventual
measurement machine a different subset will be missing on any given day.

Three answers were possible:

1. **Substitute zero.** `analysis.io`'s run-record schema accepts numbers and
   lists of numbers, so a zero is the path of least resistance. It is also
   the worst answer available: a zero for CPU-seconds-per-event does not
   look like an error, it looks like a *very good result*, and it would drag
   every aggregate it entered toward zero while passing every fidelity
   monitor.
2. **Fail the run.** Refuse to write a record at all unless every input was
   read. Defensible, and unworkable: it would mean no run could be recorded
   on any cluster missing any one scrape target, including the calibration
   and shape-testing runs that are the whole point of having a harness before
   the measurement machine exists.
3. **Record the absence explicitly**, and let it propagate.

This mirrors a decision the project already took once, for machine state:
[`preflight.py`](../../experiments/harness/preflight.py) reports `skipped`
for a check it cannot perform and never guesses. The question here is
whether measurement gets the same treatment as machine state.

## Decision

**It does. An input that was not measured is never a number.**

1. **Every input carries provenance.** `harness/live.py` returns each scalar
   and series as a `Measurement`/`SeriesMeasurement` carrying its value, the
   source it came from (`k6`, `prometheus`, `cgroup`, `sysfs`,
   `emqtt-bench`, `scenario`, `config`) and enough detail to reconstruct the
   attempt — the exact PromQL, the exact file path. `source` is
   `"unavailable"` exactly when the value is `None`.

2. **An unmeasured metric is omitted from the record, not zeroed.** It does
   not appear in `metrics` at all; it is listed by name in
   `fidelity.omitted_metrics`, and the full provenance goes in
   `fidelity.collection`. `analysis.io.RunRecord.metric_values` already
   returns `None` for a metric a run does not have, which is precisely the
   "this run cannot contribute to that comparison" signal the analysis needs.

3. **An unmeasured input fails its own fidelity monitor**, with the reason
   `not measured: <what>`. Every monitor in `fidelity.py` accepts `None`.
   The run is therefore `valid=False` with an explicit reason and is flagged
   for repeat, exactly as a run that failed a real check would be — never
   silently valid.

4. **Each input has one authoritative source**, listed in `live.py`'s module
   docstring. Where two sources could answer (achieved arrival rate: the k6
   summary, or the collector's own observed event rate), the load generator
   wins when it ran, because it reports what was *offered*; the observed
   rate is a fallback for queue-only scenarios with no HTTP generator, and
   is labelled as coming from Prometheus so the two are never confused in a
   record.

5. **Some inputs are declared, not measured, and say so.** The scenario's
   target arrival rate (`source: "scenario"`) and the fidelity bounds
   (`source: "config"`) are inputs to the run. Labelling them as
   measurements would be the same category error in the opposite direction.

6. **A `trace_replay` scenario has no intended arrival rate**, and reports
   that as unavailable rather than supplying a nominal stand-in. The
   achieved-versus-intended monitor is not meaningful for a replayed trace;
   saying so is more use than comparing against an invented number. (The
   dry-run path keeps its labelled placeholder — that path is for testing
   pipeline shape, and is marked synthetic throughout.)

## Consequences

- **Early real runs will be invalid, loudly, and that is correct.** A run on
  a cluster with no cAdvisor scrape fails `generator_vs_sut_cpu` and omits
  `cost_proxy`. The record still exists, is still analysable for what it
  did capture, and states plainly what it did not. Finding this out from a
  run record beats finding it out from a results table.
- **Provenance makes a record auditable after the fact.** "Where did this
  p95 come from?" is answered by the record itself — k6's own
  `http_req_duration`, or a `histogram_quantile` over the collector's
  histogram, with the query written out.
- **The scrape gaps became visible as deployment work**, not as a mystery.
  Adding the cAdvisor and RabbitMQ scrape targets is now a prerequisite with
  a stated reason (H1's cost proxy and H5's primary metric have no other
  source), rather than something noticed when the results chapter is empty.
- **`emqtt-bench`'s drop counters remain unverified** against a real binary,
  which has never been available in any environment this repository has been
  developed in. The parser is written against documented counter names and
  reports `unavailable` on a mismatch, so a wrong guess produces an invalid
  run rather than a wrong number. That is the containment; it is not a
  substitute for checking it once a binary exists.
- **Cost:** more code, and more complexity in `run_one`, for a property that
  in the happy path is invisible. Accepted: the failure mode it prevents is
  the one this project's own first non-negotiable exists to prevent.

## Reversal trigger

If a real campaign finds that the "omit and invalidate" policy discards runs
whose missing input is genuinely irrelevant to the comparison being made —
say, `throttle_event_count` on a machine with no thermal counters but with
every other control in place — then the policy splits: monitors become
*required* or *advisory* per metric, with the advisory ones reporting
`skipped` rather than failing, and the run's validity scoped to the metrics
it actually carries. What does **not** change under any circumstance is item
2: an unmeasured metric never enters a record as a number.

## Related

- [ADR-0013](ADR-0013-implementation-language-split.md) — the injected
  transport/`read_text` seams that make every path here testable with no
  cluster.
- [ADR-0014](ADR-0014-testbed-trust-boundary.md) — the same "fail loudly
  rather than absorb" reasoning, applied to unknown interfaces at the
  collector.
- [ADR-0015](ADR-0015-where-the-campaign-runs.md) — why the measurement
  machine is a separate concern, and why a preflight full of `skipped` is
  the harness telling the truth.
