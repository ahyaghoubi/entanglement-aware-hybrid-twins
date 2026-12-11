"""Experiment harness for the KTWIN entanglement-aware evaluation campaign
(docs/evaluation.md).

**No comparative campaign measurement exists yet.** The harness
has been driven against a real cluster -- a real Prometheus, a real
kubectl, real run records with real provenance (12-13/09/2026, see
docs/bring-up-log.md) -- but only as *seam tests*, on the Apple Silicon
bring-up laptop that ADR-0015 rules out as a measurement machine. Nothing it
has ever produced is quotable as a result.

Pinned arm64 ``k6`` and ``emqtt-bench`` images have now been exercised in
functional rehearsals on the Mac. ``tc``'s apply/teardown path passed an
isolated Docker smoke test, but not the planned cloud/edge topology.
``wrk2``, ``iperf3``, ``perf`` and ``ipmitool`` remain unexercised. Every
external-tool invocation goes through
the one :class:`~harness.runner.CommandRunner` abstraction (``runner.py``),
which is what makes that substitution possible without a code change.

``--dry-run`` remains the mode the whole pipeline is exercised in offline.
Every record it produces is marked ``fidelity.synthetic: true`` and
``python3 -m harness.run --dry-run`` prints a banner saying so. Treat every
number this package has produced as synthetic or as a seam test until a
human runs it for real, on the measurement machine, and says otherwise.

Modules:

- ``matrix.py`` -- load/validate ``experiments/matrix/*.json`` and
  ``experiments/scenarios/*.json``, and deterministically expand them into
  an ordered, interleaved run plan given a seed.
- ``runner.py`` -- the ``CommandRunner`` protocol, ``SubprocessRunner``
  (real; exercised live, but by no offline test) and ``DryRunRunner``
  (records invocations, returns scripted or synthetic-but-labelled output).
- ``preflight.py`` -- the machine-state controls docs/evaluation.md
  requires, each a discrete pass/fail/skipped check.
- ``energy.py`` -- energy readers (wall-plug/RAPL/IPMI, each degrading to
  ``available: false``) and the pure CPU-time-proportional attribution maths.
- ``fidelity.py`` -- the fidelity monitors, including the real
  ``analysis.changepoint.detect_steady_state`` steady-state check.
- ``collect.py`` -- Prometheus range queries, k6/wrk2 summary parsing, cgroup
  resource stats, and the per-run environment manifest.
- ``live.py`` -- the real (non-dry-run) collection path: which source is
  authoritative for each input, and the ``measured``/``unavailable``
  provenance that keeps an unread input from ever becoming a zero.
- ``inject.py`` -- the degradation injectors: what a scenario degrades, when,
  by what means, and -- recorded separately, because they differ -- when it
  actually happened (ADR-0018).
- ``run.py`` -- orchestrate one run and a whole campaign; the CLI entry
  point, ``python3 -m harness.run``.
"""

from __future__ import annotations

from . import collect, energy, fidelity, inject, live, matrix, preflight, run, runner
from .energy import EnergyReading, IdleActiveSplit, cpu_seconds_per_event, cpu_time_proportional_attribution, idle_active_split
from .fidelity import FidelityCheck, FidelityReport, evaluate_fidelity
from .live import CollectionConfig, LiveRunData, Measurement, SeriesMeasurement, collect_live_run_data
from .matrix import (
    Cell,
    InjectorDef,
    InterleavingPolicy,
    MatrixBundle,
    MatrixError,
    PlannedRun,
    RepetitionPolicy,
    RunMatrix,
    ScenarioDef,
    SystemDef,
    TwinInterfaceDef,
    WorkloadDef,
    expand_plan,
    load_bundle,
)
from .preflight import CheckResult, PreflightContext, PreflightReport
from .preflight import run_all as run_preflight
from .inject import InjectionOutcome, InjectionPlan, Stimulus, build_injection_plan, resolve_stimulus
from .run import CampaignResult, run_campaign, run_one
from .runner import CommandRunner, CompletedCommand, DryRunRunner, ScriptedResponse, SubprocessRunner

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "collect",
    "energy",
    "fidelity",
    "inject",
    "live",
    "matrix",
    "preflight",
    "run",
    "runner",
    # matrix
    "Cell",
    "InjectorDef",
    "InterleavingPolicy",
    "MatrixBundle",
    "MatrixError",
    "PlannedRun",
    "RepetitionPolicy",
    "RunMatrix",
    "ScenarioDef",
    "SystemDef",
    "TwinInterfaceDef",
    "WorkloadDef",
    "expand_plan",
    "load_bundle",
    # runner
    "CommandRunner",
    "CompletedCommand",
    "DryRunRunner",
    "ScriptedResponse",
    "SubprocessRunner",
    # preflight
    "CheckResult",
    "PreflightContext",
    "PreflightReport",
    "run_preflight",
    # energy
    "EnergyReading",
    "IdleActiveSplit",
    "cpu_seconds_per_event",
    "cpu_time_proportional_attribution",
    "idle_active_split",
    # fidelity
    "FidelityCheck",
    "FidelityReport",
    "evaluate_fidelity",
    # live
    "CollectionConfig",
    "LiveRunData",
    "Measurement",
    "SeriesMeasurement",
    "collect_live_run_data",
    # inject
    "InjectionOutcome",
    "InjectionPlan",
    "Stimulus",
    "build_injection_plan",
    "resolve_stimulus",
    # run
    "CampaignResult",
    "run_campaign",
    "run_one",
]
