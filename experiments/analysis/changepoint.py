"""Steady-state detection on a per-run time series.

In the spirit of the changepoint-based warmup/steady-state analysis of
Barrett, E., Bolz-Tereick, C.F., Killick, R., Mount, S. and Tratt, L.,
'Virtual Machine Warmup Blows Hot and Cold', Proceedings of the ACM on
Programming Languages (OOPSLA), 1(OOPSLA), 2017, Article 52: detect whether,
and where, a series of per-iteration measurements settles into a steady
state, rather than assuming a fixed warmup length.

The detector here is binary segmentation on the segment mean, accepting a
split only when it reduces the residual sum of squares enough to justify the
extra model parameter under a BIC-style criterion (cf. Yao, Y-C.,
'Estimating the Number of Change-Points via Schwarz' Criterion', Statistics
& Probability Letters, 6(3), 1988, pp.181-189): comparing

    BIC(no split)   = n * ln(RSS0 / n) + 1 * ln(n)
    BIC(split at k) = n * ln(RSS(k) / n) + 2 * ln(n)

(one mean parameter vs two), a split is accepted iff BIC(split) < BIC(no
split), i.e. ``n * ln(RSS(k) / RSS0) < -ln(n)``. This is a full binary
segmentation (Scott, A.J. and Knott, M., 'A Cluster Analysis Method for
Grouping Means in the Analysis of Variance', Biometrics, 30(3), 1974,
pp.507-512, is the classical reference for the underlying idea of splitting
on the mean), not the PELT algorithm Barrett et al. use via R's `changepoint`
package -- PELT is not reimplemented here to keep the pipeline
dependency-free and simple; binary segmentation is a standard, well
understood approximation to the same problem.

docs/evaluation.md requires runs without a steady segment to be *reported,
not silently discarded*. Accordingly, :func:`detect_steady_state` always
returns a :class:`SteadyState`, with ``reached=False`` and a ``reason`` when
no steady segment is found, and this module deliberately provides no
function that filters or drops such runs.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Sequence

__all__ = [
    "SteadyState",
    "binary_segmentation",
    "detect_steady_state",
]

_EPS = 1e-12


def _validate_series(series: Sequence[float], *, name: str = "series") -> list[float]:
    if series is None:
        raise ValueError(f"{name} must not be None")
    values = list(series)
    if len(values) == 0:
        raise ValueError(f"{name} must not be empty")
    out: list[float] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{name} must contain only numeric values, got {value!r}")
        as_float = float(value)
        if math.isnan(as_float) or math.isinf(as_float):
            raise ValueError(f"{name} must not contain NaN/infinite values")
        out.append(as_float)
    return out


def _rss(segment: Sequence[float]) -> float:
    if not segment:
        return 0.0
    m = sum(segment) / len(segment)
    return sum((v - m) ** 2 for v in segment)


def _best_split(segment: Sequence[float], min_segment_length: int) -> tuple[int, float] | None:
    n = len(segment)
    if n < 2 * min_segment_length:
        return None
    best_k: int | None = None
    best_rss: float | None = None
    for k in range(min_segment_length, n - min_segment_length + 1):
        rss = _rss(segment[:k]) + _rss(segment[k:])
        if best_rss is None or rss < best_rss:
            best_rss = rss
            best_k = k
    assert best_k is not None and best_rss is not None
    return best_k, best_rss


def _bic_accepts_split(rss0: float, rss1: float, n: int) -> bool:
    rss0 = max(rss0, _EPS)
    rss1 = max(rss1, _EPS)
    return n * math.log(rss1 / rss0) < -math.log(n)


def binary_segmentation(series: Sequence[float], *, min_segment_length: int = 5) -> list[int]:
    """Changepoint indices for a mean shift in ``series``, via BIC-penalised
    binary segmentation.

    Each returned index ``i`` marks the first sample of a new segment (so a
    changepoint at index 30 means ``series[:30]`` and ``series[30:]`` are the
    two sides of that split). No segment produced by the recursion is
    shorter than ``min_segment_length`` -- the search for a split point ``k``
    is restricted to ``min_segment_length <= k <= len(segment) -
    min_segment_length``, so ``min_segment_length`` is respected by
    construction at every level of the recursion.
    """
    values = _validate_series(series)
    if min_segment_length < 1:
        raise ValueError("min_segment_length must be >= 1")
    changepoints: list[int] = []

    def _recurse(start: int, end: int) -> None:
        segment = values[start:end]
        n = len(segment)
        if n < 2 * min_segment_length:
            return
        split = _best_split(segment, min_segment_length)
        if split is None:
            return
        k, rss1 = split
        rss0 = _rss(segment)
        if _bic_accepts_split(rss0, rss1, n):
            cp = start + k
            changepoints.append(cp)
            _recurse(start, cp)
            _recurse(cp, end)

    _recurse(0, len(values))
    changepoints.sort()
    return changepoints


def _segment_means(values: Sequence[float], changepoints: Sequence[int]) -> list[float]:
    bounds = [0, *changepoints, len(values)]
    return [
        sum(values[bounds[i]:bounds[i + 1]]) / (bounds[i + 1] - bounds[i])
        for i in range(len(bounds) - 1)
    ]


@dataclass(frozen=True)
class SteadyState:
    """Steady-state detection result for one per-run time series.

    ``reached=False`` carries ``start_index=None`` and ``warmup_samples`` set
    to the full series length (the whole run is unusable as "steady" data,
    by design -- see the module docstring on not silently discarding these
    runs). ``changepoints``/``segment_means`` are always populated (possibly
    empty), regardless of ``reached``, so the run can still be reported.
    """

    reached: bool
    start_index: int | None
    warmup_samples: int
    reason: str
    changepoints: list[int] = field(default_factory=list)
    segment_means: list[float] = field(default_factory=list)


def detect_steady_state(
    series: Sequence[float],
    *,
    min_segment_length: int = 5,
    minimum_steady_length: int | None = None,
) -> SteadyState:
    """Detect whether, and where, ``series`` reaches a steady state.

    Runs :func:`binary_segmentation` and treats the segment after the *last*
    detected changepoint as the steady-state candidate. If there are no
    changepoints at all, the series is stationary from the start. If the
    final segment is shorter than ``minimum_steady_length`` (default: equal
    to ``min_segment_length``; callers wanting a stricter "never settling"
    check should pass a larger value, since the last leaf segment of a
    recursive split can be as short as ``min_segment_length`` even for a
    series that is still drifting overall), the run has not demonstrably
    reached steady state and ``reached=False`` is returned with a reason --
    never silently dropped.
    """
    values = _validate_series(series)
    if min_segment_length < 1:
        raise ValueError("min_segment_length must be >= 1")
    if minimum_steady_length is None:
        minimum_steady_length = min_segment_length
    n = len(values)

    if n < 2 * min_segment_length:
        return SteadyState(
            reached=False, start_index=None, warmup_samples=n,
            reason=(
                f"series too short ({n} samples) to test for a changepoint with "
                f"min_segment_length={min_segment_length} (need >= {2 * min_segment_length})"
            ),
            changepoints=[], segment_means=[sum(values) / n],
        )

    changepoints = binary_segmentation(values, min_segment_length=min_segment_length)

    if not changepoints:
        return SteadyState(
            reached=True, start_index=0, warmup_samples=0,
            reason="no changepoint detected; series is stationary from the first sample",
            changepoints=[], segment_means=_segment_means(values, []),
        )

    last_cp = changepoints[-1]
    steady_len = n - last_cp
    segment_means = _segment_means(values, changepoints)
    if steady_len >= minimum_steady_length:
        return SteadyState(
            reached=True, start_index=last_cp, warmup_samples=last_cp,
            reason=(
                f"steady segment of {steady_len} samples found after the last detected "
                f"changepoint at index {last_cp}"
            ),
            changepoints=changepoints, segment_means=segment_means,
        )
    return SteadyState(
        reached=False, start_index=None, warmup_samples=n,
        reason=(
            f"no segment reached minimum_steady_length={minimum_steady_length}: the last "
            f"detected changepoint is at index {last_cp}, only {steady_len} samples before "
            "the end of the series -- it is still shifting"
        ),
        changepoints=changepoints, segment_means=segment_means,
    )
