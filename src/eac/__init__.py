"""The Entanglement-Aware Controller (EAC): a MAPE-K loop over Twin Interfaces.

Governing docs: docs/design.md#the-entanglement-aware-controller-eac, the
"Hybrid execution model" and "The EAC as a MAPE-K loop" sections; ADR-0004
(controller form and blue/green mode switching); ADR-0005 (what ODTE means —
PT->DT is the primary controlled variable).

Modules, in MAPE-K order:

knowledge   K — targets, twin graph, controller-owned state (no I/O, no clock)
monitor     M — Prometheus / RabbitMQ / forecaster adapters -> Snapshot
analyse     A — pure Snapshot + Knowledge -> Assessment
plan        P — the pure rule/threshold policy -> ordered Action list
execute     E — Executor protocol: KubernetesExecutor (real) / DryRunExecutor
loop        the reconcile loop tying M-A-P-E-K together, plus its own metrics

Standard library only at runtime; every test in ``src/tests/test_eac_*.py``
runs offline against fakes — there is no Kubernetes cluster in this build.
"""

from __future__ import annotations

__all__ = ["analyse", "execute", "knowledge", "loop", "monitor", "plan"]

__version__ = "0.1.0"
