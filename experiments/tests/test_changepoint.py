"""Known-answer tests for analysis.changepoint.

All fixtures are synthetic (hand-built deterministic sequences), not
measurements of any real system.
"""

from __future__ import annotations

import math

import pytest

from analysis.changepoint import binary_segmentation, detect_steady_state


def _step_series(before: float, after: float, n_before: int, n_after: int) -> list[float]:
    """A mean-shift series with small deterministic (non-random) jitter, so
    it is not perfectly flat but is fully reproducible."""
    series = [before + 0.3 * math.sin(i) for i in range(n_before)]
    series += [after + 0.3 * math.sin(i) for i in range(n_after)]
    return series


def test_injected_step_change_detected_near_the_right_index() -> None:
    series = _step_series(before=10.0, after=20.0, n_before=30, n_after=30)
    changepoints = binary_segmentation(series, min_segment_length=5)
    assert len(changepoints) == 1
    assert abs(changepoints[0] - 30) <= 3  # tolerance around the injected index


def test_injected_step_change_reflected_in_steady_state_result() -> None:
    series = _step_series(before=10.0, after=20.0, n_before=30, n_after=30)
    result = detect_steady_state(series, min_segment_length=5)
    assert result.reached is True
    assert result.start_index is not None
    assert abs(result.start_index - 30) <= 3
    assert result.warmup_samples == result.start_index
    assert len(result.segment_means) == 2
    assert result.segment_means[0] == pytest.approx(10.0, abs=0.5)
    assert result.segment_means[1] == pytest.approx(20.0, abs=0.5)


def test_stationary_series_yields_no_changepoint() -> None:
    series = [50.0 + 0.5 * math.sin(i * 0.7) for i in range(40)]
    changepoints = binary_segmentation(series, min_segment_length=5)
    assert changepoints == []

    result = detect_steady_state(series, min_segment_length=5)
    assert result.reached is True
    assert result.start_index == 0
    assert result.warmup_samples == 0
    assert "stationary" in result.reason


def test_never_settling_series_returns_reached_false_with_reason() -> None:
    """Eight alternating blocks of 12 samples each (10.0, 30.0, 10.0, ...),
    96 samples total: the series keeps shifting mean right up to the last
    12 samples, so with a minimum_steady_length of 20 no segment is long
    enough to call "steady".
    """
    blocks: list[float] = []
    for i in range(8):
        value = 10.0 if i % 2 == 0 else 30.0
        blocks.extend([value + 0.1 * math.sin(j) for j in range(12)])
    assert len(blocks) == 96

    result = detect_steady_state(blocks, min_segment_length=5, minimum_steady_length=20)
    assert result.reached is False
    assert result.start_index is None
    assert result.warmup_samples == len(blocks)
    assert result.reason  # a reason must always be given
    assert "steady" in result.reason.lower() or "shifting" in result.reason.lower()
    # The series is not silently dropped: changepoints/segment_means are
    # still populated for reporting even though reached is False.
    assert len(result.changepoints) > 0


def test_minimum_segment_length_is_respected() -> None:
    series = _step_series(before=1.0, after=50.0, n_before=25, n_after=25)
    min_len = 7
    changepoints = binary_segmentation(series, min_segment_length=min_len)
    bounds = [0, *changepoints, len(series)]
    gaps = [bounds[i + 1] - bounds[i] for i in range(len(bounds) - 1)]
    assert all(gap >= min_len for gap in gaps), gaps


def test_minimum_segment_length_respected_with_multiple_changepoints() -> None:
    # Three segments, each of length 15, means 10 -> 40 -> 10.
    series = (
        [10.0 + 0.2 * math.sin(i) for i in range(15)]
        + [40.0 + 0.2 * math.sin(i) for i in range(15)]
        + [10.0 + 0.2 * math.sin(i) for i in range(15)]
    )
    min_len = 5
    changepoints = binary_segmentation(series, min_segment_length=min_len)
    bounds = [0, *changepoints, len(series)]
    gaps = [bounds[i + 1] - bounds[i] for i in range(len(bounds) - 1)]
    assert all(gap >= min_len for gap in gaps), gaps
    # And it should actually find both real transitions (near 15 and 30).
    assert any(abs(cp - 15) <= 3 for cp in changepoints)
    assert any(abs(cp - 30) <= 3 for cp in changepoints)


def test_series_too_short_reports_rather_than_crashes() -> None:
    result = detect_steady_state([1.0, 2.0, 3.0], min_segment_length=5)
    assert result.reached is False
    assert result.warmup_samples == 3
    assert "too short" in result.reason


def test_validation_rejects_empty_or_non_numeric() -> None:
    with pytest.raises(ValueError):
        binary_segmentation([], min_segment_length=5)
    with pytest.raises(ValueError):
        binary_segmentation([1.0, float("nan"), 2.0], min_segment_length=1)
    with pytest.raises(ValueError):
        detect_steady_state([1.0, "not a number"], min_segment_length=1)  # type: ignore[list-item]
