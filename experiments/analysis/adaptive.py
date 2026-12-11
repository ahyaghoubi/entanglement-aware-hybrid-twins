"""Adaptive repetition rule (docs/evaluation.md, 'Method & rigour').

Start at 10 runs per scenario x system cell and continue sampling until the
bootstrap 95% CI half-width on the median falls below a pre-declared
fraction of the median. Tail percentiles (p95/p99) converge more slowly than
the median under FaaS-style run-to-run variance (Maricq, A., Duplyakin, D.,
Jimenez, I., Maltzahn, C., Stutsman, R. and Ricci, R., 'Taming Performance
Variability', USENIX OSDI, 2018), so this module supports a *different*
convergence target per statistic rather than a single one, via
:func:`plan_report`.

This module is what replaces the void "n>=3 repetitions" rule: with n1=n2=3
the smallest achievable two-sided Mann-Whitney p is 0.10 (see
``analysis.stats.mann_whitney_u`` and
``test_stats.test_n3_minimum_p_is_0_10_and_significance_is_impossible`` in
test_stats.py), so no comparison at a fixed n=3 can ever be significant.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Mapping, Sequence

from .stats import BootstrapCI, bootstrap_ci, median, quantile

__all__ = [
    "AdaptiveDecision",
    "CellPlan",
    "ci_half_width_fraction",
    "p95",
    "p99",
    "plan_report",
    "should_continue",
]

Statistic = Callable[[Sequence[float]], float]


def p95(sample: Sequence[float]) -> float:
    """95th percentile, via :func:`analysis.stats.quantile`."""
    return quantile(sample, 0.95)


def p99(sample: Sequence[float]) -> float:
    """99th percentile, via :func:`analysis.stats.quantile`."""
    return quantile(sample, 0.99)


def ci_half_width_fraction(
    sample: Sequence[float],
    *,
    statistic: Statistic = median,
    confidence: float = 0.95,
    resamples: int = 2000,
    seed: int = 0,
) -> float:
    """Bootstrap CI half-width on ``statistic(sample)``, as a fraction of the
    point estimate.

    Returns ``math.inf`` when the point estimate is exactly zero (a
    fractional convergence target is undefined there; treated as
    "not converged" rather than raising).
    """
    ci: BootstrapCI = bootstrap_ci(
        sample, statistic=statistic, confidence=confidence, resamples=resamples, seed=seed
    )
    half_width = (ci.upper - ci.lower) / 2.0
    if ci.point_estimate == 0.0:
        return math.inf
    return half_width / abs(ci.point_estimate)


@dataclass(frozen=True)
class AdaptiveDecision:
    """One adaptive-repetition decision for a single statistic on one cell."""

    n: int
    fraction: float
    target_fraction: float
    status: str  # "continue" | "converged" | "max_n_without_convergence"
    reason: str

    @property
    def continue_sampling(self) -> bool:
        return self.status == "continue"


def should_continue(
    sample: Sequence[float],
    target_fraction: float,
    *,
    statistic: Statistic = median,
    minimum_n: int = 10,
    maximum_n: int | None = None,
    confidence: float = 0.95,
    resamples: int = 2000,
    seed: int = 0,
) -> AdaptiveDecision:
    """Adaptive-repetition decision for one scenario x system cell.

    Below ``minimum_n`` always continues (the pre-declared floor from
    docs/evaluation.md, "start at 10 runs"), regardless of the CI width.
    Once at or above ``minimum_n``, continues until the bootstrap CI
    half-width on ``statistic`` falls to ``target_fraction`` of the point
    estimate, or ``maximum_n`` is reached first -- in which case the cell is
    reported as ``"max_n_without_convergence"`` (never as a silent
    "continue forever").
    """
    if target_fraction <= 0:
        raise ValueError("target_fraction must be > 0")
    n = len(sample)
    if n < minimum_n:
        return AdaptiveDecision(
            n=n, fraction=math.inf, target_fraction=target_fraction, status="continue",
            reason=f"n={n} is below the pre-declared minimum of {minimum_n} runs",
        )
    fraction = ci_half_width_fraction(
        sample, statistic=statistic, confidence=confidence, resamples=resamples, seed=seed
    )
    if fraction <= target_fraction:
        return AdaptiveDecision(
            n=n, fraction=fraction, target_fraction=target_fraction, status="converged",
            reason=(
                f"bootstrap {confidence:.0%} CI half-width is {fraction:.4f} of the point "
                f"estimate, at or below the target {target_fraction:.4f}"
            ),
        )
    if maximum_n is not None and n >= maximum_n:
        return AdaptiveDecision(
            n=n, fraction=fraction, target_fraction=target_fraction,
            status="max_n_without_convergence",
            reason=(
                f"reached maximum_n={maximum_n} runs without the CI half-width "
                f"({fraction:.4f}) falling to the target ({target_fraction:.4f}); report "
                "this cell as non-converged rather than sampling indefinitely"
            ),
        )
    return AdaptiveDecision(
        n=n, fraction=fraction, target_fraction=target_fraction, status="continue",
        reason=(
            f"bootstrap {confidence:.0%} CI half-width is {fraction:.4f} of the point "
            f"estimate, above the target {target_fraction:.4f}"
        ),
    )


@dataclass(frozen=True)
class CellPlan:
    """Per-cell adaptive-repetition summary, across one or more statistics."""

    cell_id: str
    n: int
    status: str  # "converged" | "continue" | "max_n_without_convergence"
    per_statistic: dict[str, AdaptiveDecision] = field(default_factory=dict)

    @property
    def converged(self) -> bool:
        return self.status == "converged"


_DEFAULT_TARGETS: dict[str, tuple[Statistic, float]] = {"median": (median, 0.10)}


def plan_report(
    cells: Mapping[str, Sequence[float]],
    targets: Mapping[str, tuple[Statistic, float]] | None = None,
    *,
    minimum_n: int = 10,
    maximum_n: int | None = None,
    confidence: float = 0.95,
    resamples: int = 2000,
    seed: int = 0,
) -> list[CellPlan]:
    """Per-cell adaptive-repetition plan across one or more named statistics.

    ``cells`` maps a cell identifier (e.g. ``"smart-city-1n-burst/Ours"``) to
    its collected per-run sample. ``targets`` maps a statistic name to
    ``(callable, target_fraction)``; the default is just the median at a 10%
    target. Pass e.g. ``{"median": (stats.median, 0.10), "p95": (adaptive.p95,
    0.20)}`` to require both the median and the slower-converging p95 to
    reach their own CI targets before a cell counts as converged.

    A cell's overall ``status`` is ``"converged"`` only when every statistic
    in ``targets`` has converged; if any statistic hit ``maximum_n`` without
    converging the cell is reported as ``"max_n_without_convergence"`` --
    every cell is always included in the returned plan, never dropped.
    """
    resolved_targets = dict(targets) if targets is not None else _DEFAULT_TARGETS
    if not resolved_targets:
        raise ValueError("targets must contain at least one statistic")
    plans: list[CellPlan] = []
    for cell_id, sample in cells.items():
        per_stat: dict[str, AdaptiveDecision] = {}
        for name, (fn, target_fraction) in resolved_targets.items():
            per_stat[name] = should_continue(
                sample, target_fraction, statistic=fn, minimum_n=minimum_n,
                maximum_n=maximum_n, confidence=confidence, resamples=resamples, seed=seed,
            )
        statuses = {decision.status for decision in per_stat.values()}
        if statuses == {"converged"}:
            status = "converged"
        elif "max_n_without_convergence" in statuses:
            status = "max_n_without_convergence"
        else:
            status = "continue"
        plans.append(CellPlan(cell_id=cell_id, n=len(sample), status=status, per_statistic=per_stat))
    return plans
