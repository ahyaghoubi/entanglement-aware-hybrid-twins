"""Tests for analysis.robustness: the block bootstrap and the re-decided
criteria used to check campaign 4's verdicts (19/12/2026)."""

from __future__ import annotations

import pytest

from analysis.io import RunRecord
from analysis.preregistration import Criterion, evaluate_criterion
from analysis.robustness import (
    VARIANTS,
    arm_blocks,
    block_bootstrap_a12_ci,
    block_bootstrap_contrast_ci,
    decide,
    spread,
)
from analysis.stats import median, vargha_delaney_a12


def _record(system: str, seed: int, rep: int, value: float, valid: bool = True) -> RunRecord:
    return RunRecord(
        run_id=f"s__{system}__rep{rep:03d}", system=system, scenario="s", seed=seed,
        git_sha="x", started_at="2026-11-07T00:00:00Z", metrics={"m": value},
        fidelity={"valid": valid},
    )


def _criterion(kind: str, direction: str, margin: float) -> Criterion:
    return Criterion(
        id="c", hypothesis="H", kind=kind, metric="m", direction=direction,
        treatment="t", reference="r", scenarios=("s",), margin=margin,
        status="confirmatory", rationale="test fixture",
    )


def _records(t_values, r_values, per_block: int = 2) -> list[RunRecord]:
    out = []
    for i, v in enumerate(t_values):
        out.append(_record("t", 100 + i // per_block, i + 1, v))
    for i, v in enumerate(r_values):
        out.append(_record("r", 100 + i // per_block, i + 1, v))
    return out


def test_point_estimates_match_the_unblocked_statistics():
    t = {1: [1.0, 2.0], 2: [3.0, 4.0], 3: [5.0, 6.0]}
    r = {1: [2.0, 2.0], 2: [4.0, 4.0], 3: [4.0, 8.0]}
    ci = block_bootstrap_contrast_ci(t, r, resamples=200, seed=1)
    assert ci.point_estimate == pytest.approx(median([1, 2, 3, 4, 5, 6]) / median([2, 2, 4, 4, 4, 8]))
    a = block_bootstrap_a12_ci(t, r, resamples=200, seed=1)
    assert a.point_estimate == pytest.approx(vargha_delaney_a12([1, 2, 3, 4, 5, 6], [2, 2, 4, 4, 4, 8]).a12)
    assert ci.lower <= ci.point_estimate <= ci.upper


def test_same_seed_is_reproducible_and_wider_confidence_is_wider():
    t = {i: [float(i), float(i) + 0.5] for i in range(8)}
    r = {i: [float(i) + 1.0, float(i) + 2.0] for i in range(8)}
    a = block_bootstrap_contrast_ci(t, r, contrast="difference", resamples=500, seed=7)
    b = block_bootstrap_contrast_ci(t, r, contrast="difference", resamples=500, seed=7)
    assert (a.lower, a.upper) == (b.lower, b.upper)
    wide = block_bootstrap_contrast_ci(t, r, contrast="difference", confidence=0.99, resamples=500, seed=7)
    assert wide.lower <= a.lower and wide.upper >= a.upper


def test_blocks_move_both_arms_together():
    # Each block shifts both arms by the same large amount; within a block
    # the treatment is always 1 lower. Resampling blocks jointly keeps the
    # difference of medians near -1; resampling arms independently would not.
    t = {i: [100.0 * i] for i in range(10)}
    r = {i: [100.0 * i + 1.0] for i in range(10)}
    ci = block_bootstrap_contrast_ci(t, r, contrast="difference", resamples=2000, seed=0)
    assert ci.point_estimate == pytest.approx(-1.0)
    assert -1.0 - 1e-9 <= ci.lower and ci.upper <= -1.0 + 1e-9


def test_complete_separation_gives_a12_bounds_of_one():
    t = {i: [10.0 + i, 10.5 + i] for i in range(5)}
    r = {i: [float(i), 0.5 + i] for i in range(5)}
    ci = block_bootstrap_a12_ci(t, r, resamples=300, seed=0)
    assert ci.lower == pytest.approx(1.0) and ci.upper == pytest.approx(1.0)


def test_arms_must_share_their_blocks():
    with pytest.raises(ValueError, match="same blocks"):
        block_bootstrap_contrast_ci({1: [1.0], 2: [2.0]}, {1: [1.0]}, resamples=10)


def test_arm_blocks_groups_by_seed_and_drops_invalid_runs():
    records = _records([1.0, 2.0, 3.0, 4.0], [5.0, 6.0, 7.0, 8.0])
    records.append(_record("t", 100, 9, 99.0, valid=False))
    c = _criterion("non_inferiority", "lower_is_better", 1.1)
    assert arm_blocks(records, c, "t") == {100: [1.0, 2.0], 101: [3.0, 4.0]}


@pytest.mark.parametrize("kind,direction,margin", [
    ("non_inferiority", "lower_is_better", 1.1),
    ("non_inferiority", "higher_is_better", 1.02),
    ("superiority", "higher_is_better", 0.64),
    ("superiority", "lower_is_better", 0.56),
])
def test_registered_variant_reproduces_evaluate_criterion(kind, direction, margin):
    t = [1.0 + 0.05 * i for i in range(10)]
    r = [1.2 + 0.04 * i for i in range(10)]
    records = _records(t, r)
    c = _criterion(kind, direction, margin)
    registered = evaluate_criterion(records, c, resamples=500, seed=3)
    mine = decide(records, c, VARIANTS[0], family=8, resamples=500, seed=3)
    assert mine.verdict == registered.verdict
    assert mine.point == pytest.approx(registered.observed)
    expected_bound = registered.interval.upper if kind == "non_inferiority" else registered.interval.lower
    assert mine.bound == pytest.approx(expected_bound)


def test_bonferroni_only_widens():
    records = _records([1.0 + 0.01 * i for i in range(10)], [1.0 + 0.012 * i for i in range(10)])
    c = _criterion("non_inferiority", "lower_is_better", 1.1)
    plain = decide(records, c, VARIANTS[0], family=8, resamples=1000, seed=0)
    adjusted = decide(records, c, VARIANTS[2], family=8, resamples=1000, seed=0)
    assert adjusted.confidence == pytest.approx(1 - 0.05 / 8)
    assert adjusted.bound >= plain.bound


def test_spread_reports_quartiles_and_range():
    s = spread([4.0, 1.0, 3.0, 2.0, 5.0], scale=10.0)
    assert (s.n, s.median, s.q1, s.q3, s.minimum, s.maximum) == (5, 30.0, 20.0, 40.0, 10.0, 50.0)
