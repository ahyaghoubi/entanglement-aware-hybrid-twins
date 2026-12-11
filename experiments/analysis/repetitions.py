"""Apply the adaptive repetition rule to a real campaign (ADR-0027).

``adaptive.py`` tests one sample against one target. This module decides,
for every cell a pre-registered criterion compares, whether that cell needs
more runs, and which cells the next round of runs should cover:

- only confirmatory criteria drive extra runs (exploratory ones are reported);
- a constant sample of at least the minimum has converged;
- a censored cell (fewer values than runs) continues until it has the
  minimum number of values or reaches the cap in runs;
- a statistic whose point estimate is exactly zero is left out of the decision;
- a cell that must continue brings its criterion's partner cell in the same
  scenario with it, so the next block is balanced between the two.

Prints statuses and CI half-width fractions only, never a metric value.

    PYTHONPATH=experiments python3 -m analysis.repetitions --runs DIR [--json]
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import adaptive, io, report
from .stats import median

__all__ = ["CellAssessment", "Policy", "assess", "load_policy", "next_round", "main"]

_STATISTICS = {"median": median, "p95": adaptive.p95, "p99": adaptive.p99}


@dataclass(frozen=True)
class Policy:
    minimum_per_cell: int
    maximum_per_cell: int
    targets: Mapping[str, float]


@dataclass(frozen=True)
class CellAssessment:
    metric: str
    scenario: str
    system: str
    criteria: tuple[str, ...]
    confirmatory: bool
    runs: int  # record files for the cell, valid or not
    values: int  # valid runs that carry the metric
    status: str  # converged | continue | max_n_without_convergence | not_run
    reason: str
    fractions: dict[str, float | None] = field(default_factory=dict)

    @property
    def cell_id(self) -> str:
        return f"{self.scenario}__{self.system}"


def load_policy(run_matrix_path: str | Path) -> Policy:
    raw = json.loads(Path(run_matrix_path).read_text())["repetition_policy"]
    targets = dict(raw.get("convergence_targets") or {"median": 0.10})
    unknown = sorted(set(targets) - set(_STATISTICS))
    if unknown:
        raise ValueError(f"unknown convergence statistic(s) {unknown}")
    return Policy(
        minimum_per_cell=int(raw["minimum_per_cell"]),
        maximum_per_cell=int(raw.get("maximum_per_cell") or 10**9),
        targets=targets,
    )


def _run_counts(records: Sequence[io.RunRecord]) -> dict[tuple[str, str], int]:
    counts: dict[tuple[str, str], int] = {}
    for record in records:
        key = (record.scenario, record.system)
        counts[key] = counts.get(key, 0) + 1
    return counts


def _assess_sample(
    sample: Sequence[float], runs: int, policy: Policy,
) -> tuple[str, str, dict[str, float | None]]:
    minimum, maximum = policy.minimum_per_cell, policy.maximum_per_cell
    if runs == 0:
        return "not_run", "no runs of this cell in the campaign", {}
    if len(sample) < minimum:
        if runs >= maximum:
            return "max_n_without_convergence", f"{len(sample)} values from {runs} runs, at the {maximum}-run cap", {}
        return "continue", f"{len(sample)} values from {runs} runs, below the minimum of {minimum} values", {}
    if len(set(sample)) == 1:
        return "converged", "every value identical; zero-width interval", {}
    fractions: dict[str, float | None] = {}
    deciding: dict[str, adaptive.AdaptiveDecision] = {}
    for name, target in policy.targets.items():
        statistic = _STATISTICS[name]
        if statistic(sample) == 0.0:
            fractions[name] = None  # ADR-0027 rule 5: undefined, left out
            continue
        decision = adaptive.should_continue(
            sample, target, statistic=statistic, minimum_n=minimum, maximum_n=None,
        )
        fractions[name] = decision.fraction
        deciding[name] = decision
    if not deciding:
        return "converged", "every point estimate zero; fractional targets undefined", fractions
    if all(d.status == "converged" for d in deciding.values()):
        return "converged", "every target met", fractions
    if runs >= maximum:
        return "max_n_without_convergence", f"targets not met at the {maximum}-run cap", fractions
    missed = [name for name, d in deciding.items() if d.status != "converged"]
    return "continue", f"target not met: {', '.join(missed)}", fractions


def assess(
    records: Sequence[io.RunRecord], criteria: Sequence[Mapping[str, Any]], policy: Policy,
) -> list[CellAssessment]:
    """One assessment per (metric, scenario, system) a criterion compares."""
    runs = _run_counts(records)
    valid = [r for r in records if r.fidelity.get("valid") is True]
    cells: dict[tuple[str, str, str], list[Mapping[str, Any]]] = {}
    for criterion in criteria:
        for scenario in criterion["scenarios"]:
            for system in (criterion["treatment"], criterion.get("reference")):
                if system:
                    cells.setdefault((criterion["metric"], scenario, system), []).append(criterion)
    out: list[CellAssessment] = []
    for (metric, scenario, system), named_by in sorted(cells.items()):
        sample = report._extract_metric_values(valid, system, scenario, metric)
        n_runs = runs.get((scenario, system), 0)
        status, reason, fractions = _assess_sample(sample, n_runs, policy)
        out.append(CellAssessment(
            metric=metric, scenario=scenario, system=system,
            criteria=tuple(sorted(c["id"] for c in named_by)),
            confirmatory=any(c.get("status") == "confirmatory" for c in named_by),
            runs=n_runs, values=len(sample), status=status, reason=reason, fractions=fractions,
        ))
    return out


def next_round(
    assessments: Sequence[CellAssessment], criteria: Sequence[Mapping[str, Any]], policy: Policy,
) -> dict[str, dict[str, Any]]:
    """Cells for the next block, per scenario: ``{scenario: {"cells": [...],
    "minimum_per_cell": n}}``. Empty when nothing needs more runs.

    ``minimum_per_cell`` is the repetition count the harness must reach, one
    block (two runs per arm) beyond the furthest selected cell.
    """
    runs = {(a.scenario, a.system): a.runs for a in assessments}
    continuing = {(a.scenario, a.metric, a.system) for a in assessments if a.confirmatory and a.status == "continue"}
    selected: dict[str, set[str]] = {}
    for criterion in criteria:
        if criterion.get("status") != "confirmatory":
            continue
        arms = [s for s in (criterion["treatment"], criterion.get("reference")) if s]
        for scenario in criterion["scenarios"]:
            if not any((scenario, criterion["metric"], arm) in continuing for arm in arms):
                continue
            for arm in arms:
                if runs.get((scenario, arm), 0) < policy.maximum_per_cell:
                    selected.setdefault(scenario, set()).add(arm)
    plan: dict[str, dict[str, Any]] = {}
    for scenario, arms in sorted(selected.items()):
        furthest = max(runs.get((scenario, arm), 0) for arm in arms)
        plan[scenario] = {
            "cells": sorted(f"{scenario}__{arm}" for arm in arms),
            "minimum_per_cell": min(furthest + 2, policy.maximum_per_cell),
        }
    return plan


def _format(assessments: Sequence[CellAssessment]) -> str:
    lines = ["status | role | metric | scenario | system | runs | values | fractions | reason"]
    for a in assessments:
        fractions = ", ".join(
            f"{k} {'undefined' if v is None else f'{v:.3f}'}" for k, v in a.fractions.items()
        ) or "-"
        role = "confirmatory" if a.confirmatory else "exploratory"
        lines.append(" | ".join(str(x) for x in (
            a.status, role, a.metric, a.scenario, a.system, a.runs, a.values, fractions, a.reason,
        )))
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="analysis.repetitions", description=__doc__.splitlines()[0])
    parser.add_argument("--runs", required=True, help="directory of run records")
    parser.add_argument("--matrix", default="experiments/matrix/run-matrix.json")
    parser.add_argument("--preregistration", default="experiments/matrix/pre-registration.json")
    parser.add_argument("--json", action="store_true", help="machine-readable assessments and next round")
    args = parser.parse_args(argv)
    policy = load_policy(args.matrix)
    criteria = json.loads(Path(args.preregistration).read_text())["criteria"]
    assessments = assess(io.load_run_records(args.runs), criteria, policy)
    plan = next_round(assessments, criteria, policy)
    if args.json:
        json.dump({"assessments": [asdict(a) for a in assessments], "next_round": plan}, sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        print(_format(assessments))
        print()
        print("next round: " + (json.dumps(plan) if plan else "none; every confirmatory cell is settled"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
