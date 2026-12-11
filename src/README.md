# src/ — implementation

The measurement and control logic of the thesis, plus the deployment layer.

**What is real, and what is not.** Everything here is tested offline on a bare
Python 3.10+ interpreter with no third-party runtime dependencies
([ADR-0013](../docs/decisions/ADR-0013-implementation-language-split.md)).
The collector, forecaster, EAC, CRD layer and execution-mode operator change
were also run on a development Kubernetes cluster and, in the measurement
campaigns, on the dedicated measurement machine. Every number quoted in this
repository comes from the generated artefacts of a measurement-machine
campaign; the results themselves are reported in the paper and the thesis. See
[docs/reproduction.md](../docs/reproduction.md) for the exact boundary.

```
ktwin_common/     shared, dependency-free helpers: CloudEvents 1.0 HTTP binding,
                  Prometheus text exposition (incl. the T_d-bounded histogram),
                  a routed HTTP server, a JSON client with injectable transport,
                  RFC 3339 / duration parsing and injectable clocks
odte_collector/   the ODTE Collector: a Knative Trigger sink implementing
                  ADR-0005 Eqs. (1)-(6) for PT->DT and (7)-(11) for DT->PT,
                  plus `validation.py`, the RQ1 synthetic-trace accuracy harness
eac/              the Entanglement-Aware Controller as a MAPE-K loop:
                  knowledge / monitor / analyse / plan / execute / loop.
                  The policy core is pure and deterministic, so every rule is a
                  unit test rather than a cluster experiment
forecaster/       seasonal-naive, Holt-Winters and moving-average models with
                  prediction intervals, the burst guard, walk-forward
                  backtesting, and a KEDA `metrics-api` endpoint
twin_services/    sample Twin Services: an echo service that reports `t_exec`
                  (so the collector can include it per Eq. 2), and the optional
                  statistical anomaly detector (the D4 showcase)
manifests/        the deployment layer: CRD extension, golden rendered
                  manifests (the operator's conformance specification), k3d
                  cluster, version pins, Prometheus rules, Grafana dashboard,
                  RBAC, Knative Trigger
operator_patch/   the Go change specification for the forked ktwin-operator
                  (compiled and tested in the upstream fork worktree, not vendored here)
tests/            the offline test suite for everything above
```

## How the pieces fit

The controller **expresses intent**; the operator **renders it**
([ADR-0004](../docs/decisions/ADR-0004-controller-and-hybrid-switching.md)). So
the EAC's only cluster writes are three merge patches — `spec.executionMode` on
a Twin Interface, `spec.placementPolicy.tier`, and replica bounds on a KEDA
`ScaledObject` — which is why it needs no controller-runtime and can be Python.

The collector sits on the **event stream, not the event store**
([ADR-0009](../docs/decisions/ADR-0009-event-store-and-collector-path.md)): it is
a Trigger sink, so database latency can never leak into the metric the thesis is
trying to control.

The cross-language contract is data, not types: the CRD schema, the golden
manifests in `manifests/render/`, the Prometheus metric and label names, and the
component config schemas. `tests/test_manifests.py` asserts the manifests, the
docs and the code still agree — that is what catches drift offline.

## Running things

```bash
make test              # the whole offline suite (src + experiments)
make odte-validate     # RQ1: collector accuracy against a known-T/R/A trace
make forecast-backtest # walk-forward backtest on a seeded synthetic series
make validate          # manifest, config and doc/manifest consistency checks
```

Each component also runs standalone, for a local smoke test without a cluster:

```bash
PYTHONPATH=src python3 -m odte_collector --config <config.json> --port 8080
PYTHONPATH=src python3 -m eac --config <config.json> --once --dry-run
PYTHONPATH=src python3 -m forecaster --model holtwinters --season 60 --port 8082
```

## Where the design lives

**[DESIGN.md](DESIGN.md) is the software design** — the invariants the code is
built on, the data contracts between the two languages, the control flows, the
testing strategy, and what is deliberately absent.

[docs/design.md](../docs/design.md) is the *research* design;
[docs/implementation.md](../docs/implementation.md) is the stack and build order;
the [ADRs](../docs/decisions/) are why each thing is the way it is. Every module
docstring names the document or ADR that governs it, so a reader can always get
from a line of code back to the decision behind it.
