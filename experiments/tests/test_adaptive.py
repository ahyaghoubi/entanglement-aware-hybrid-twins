"""Tests for analysis.adaptive: the adaptive-repetition rule that replaces
the void "n>=3" rule (docs/evaluation.md).

Fixtures are synthetic and deterministic (fixed seeds throughout).
"""

from __future__ import annotations

from analysis.adaptive import AdaptiveDecision, CellPlan, p95, plan_report, should_continue
from analysis.stats import median

_RESAMPLES = 1000  # modest, for test speed; deterministic under a fixed seed


def test_low_variance_sample_converges() -> None:
    sample = [100.0 + (i % 3) * 0.1 for i in range(15)]  # tight, n >= minimum_n
    decision = should_continue(
        sample, target_fraction=0.10, minimum_n=10, resamples=_RESAMPLES, seed=1
    )
    assert isinstance(decision, AdaptiveDecision)
    assert decision.status == "converged"
    assert decision.continue_sampling is False
    assert decision.fraction <= decision.target_fraction


def test_high_variance_sample_does_not_converge_without_max_n() -> None:
    sample = [10.0, 200.0, 15.0, 190.0, 5.0, 210.0, 20.0, 180.0, 8.0, 205.0]  # n=10, wild swings
    decision = should_continue(
        sample, target_fraction=0.01, minimum_n=10, resamples=_RESAMPLES, seed=1
    )
    assert decision.status == "continue"
    assert decision.continue_sampling is True
    assert decision.fraction > decision.target_fraction


def test_high_variance_sample_reports_max_n_without_convergence() -> None:
    sample = [10.0, 200.0, 15.0, 190.0, 5.0, 210.0, 20.0, 180.0, 8.0, 205.0]  # n=10
    decision = should_continue(
        sample, target_fraction=0.01, minimum_n=10, maximum_n=10,
        resamples=_RESAMPLES, seed=1,
    )
    assert decision.status == "max_n_without_convergence"
    assert decision.continue_sampling is False
    assert decision.n == 10


def test_minimum_n_floor_is_respected_even_for_a_perfectly_stable_sample() -> None:
    # Perfectly constant sample (fraction would be 0.0, trivially "converged")
    # but n is below minimum_n, so the floor must still force "continue".
    sample = [50.0] * 5
    decision = should_continue(
        sample, target_fraction=0.10, minimum_n=10, resamples=_RESAMPLES, seed=1
    )
    assert decision.status == "continue"
    assert "minimum" in decision.reason
    assert decision.n == 5


def test_should_continue_rejects_non_positive_target_fraction() -> None:
    import pytest

    with pytest.raises(ValueError):
        should_continue([1.0, 2.0, 3.0] * 4, target_fraction=0.0, minimum_n=10)


# --------------------------------------------------------------------------- #
# Per-statistic targets and tail-percentile convergence (Maricq et al. OSDI'18)
# --------------------------------------------------------------------------- #


def test_tail_percentile_needs_more_runs_than_the_median() -> None:
    """A 10%-outlier sample: the median is essentially insensitive to the
    outliers and converges immediately, but p95 is dominated by whether an
    outlier lands in a given bootstrap resample, so it needs a much larger
    sample before its CI half-width fraction shrinks enough.

    n=10 (9 x 100.0, 1 x 1000.0): p95 fraction ~0.76 -- far from converged
    at a 0.5 target. n=100 (90 x 100.0, 10 x 1000.0, same 10% outlier rate):
    p95 fraction ~0.45 -- converged at the same 0.5 target. The median
    converges at both sizes.
    """
    small = [100.0] * 9 + [1000.0]
    large = [100.0] * 90 + [1000.0] * 10

    median_small = should_continue(small, target_fraction=0.10, minimum_n=10, statistic=median, resamples=_RESAMPLES, seed=1)
    p95_small = should_continue(small, target_fraction=0.50, minimum_n=10, statistic=p95, resamples=_RESAMPLES, seed=1)
    p95_large = should_continue(large, target_fraction=0.50, minimum_n=10, statistic=p95, resamples=_RESAMPLES, seed=1)

    assert median_small.status == "converged"
    assert p95_small.status == "continue"  # not converged at n=10
    assert p95_large.status == "converged"  # converged once more runs are available
    assert p95_large.fraction < p95_small.fraction


def test_plan_report_per_statistic_targets_honoured() -> None:
    small = [100.0] * 9 + [1000.0]  # n=10: median converges, p95 does not
    targets = {
        "median": (median, 0.10),
        "p95": (p95, 0.50),
    }
    plans = plan_report(
        {"cell-1": small}, targets, minimum_n=10, resamples=_RESAMPLES, seed=1,
    )
    assert len(plans) == 1
    plan = plans[0]
    assert isinstance(plan, CellPlan)
    assert plan.cell_id == "cell-1"
    assert plan.n == 10
    # The cell overall must NOT be "converged" -- p95 hasn't converged --
    # even though the median statistic alone has.
    assert plan.status != "converged"
    assert plan.per_statistic["median"].status == "converged"
    assert plan.per_statistic["p95"].status == "continue"


def test_plan_report_all_statistics_converged_marks_cell_converged() -> None:
    stable = [100.0 + (i % 3) * 0.1 for i in range(20)]
    targets = {"median": (median, 0.10), "p95": (p95, 0.20)}
    plans = plan_report({"cell-A": stable}, targets, minimum_n=10, resamples=_RESAMPLES, seed=1)
    assert plans[0].status == "converged"
    assert plans[0].converged is True


def test_plan_report_never_drops_a_cell() -> None:
    cells = {
        "converged-cell": [100.0 + (i % 3) * 0.1 for i in range(20)],
        "below-minimum-cell": [100.0, 101.0, 99.0],
        "non-converging-cell": [10.0, 200.0, 15.0, 190.0, 5.0, 210.0, 20.0, 180.0, 8.0, 205.0],
    }
    plans = plan_report(cells, minimum_n=10, maximum_n=10, resamples=_RESAMPLES, seed=1)
    cell_ids = {plan.cell_id for plan in plans}
    assert cell_ids == set(cells.keys())
    statuses = {plan.cell_id: plan.status for plan in plans}
    assert statuses["converged-cell"] == "converged"
    assert statuses["below-minimum-cell"] == "continue"
    assert statuses["non-converging-cell"] == "max_n_without_convergence"
