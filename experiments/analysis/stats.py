"""Core nonparametric statistics for the thesis evaluation.

Implements, from the literature rather than a numerical library (see the
package docstring in ``__init__.py`` for the stdlib-only rationale):

- Mann-Whitney U, exact and normal-approximation-with-tie-correction
  (Mann, H.B. and Whitney, D.R., 'On a Test of Whether one of Two Random
  Variables is Stochastically Larger than the Other', Ann. Math. Statist.,
  18(1), 1947, pp.50-60). Ties are handled via mid-ranks (Hollander, M.,
  Wolfe, D.A. and Chicken, E., Nonparametric Statistical Methods, 3rd ed.,
  Wiley, 2014, ch.4).
- Holm-Bonferroni step-down correction (Holm, S., 'A Simple Sequentially
  Rejective Multiple Test Procedure', Scandinavian Journal of Statistics,
  6(2), 1979, pp.65-70).
- Vargha-Delaney A12 stochastic-superiority effect size (Vargha, A. and
  Delaney, H.D., 'A Critique and Improvement of the CL Common Language
  Effect Size Statistics of McGraw and Wong', Journal of Educational and
  Behavioral Statistics, 25(2), 2000, pp.101-132), with magnitude labels and
  the "report unconditionally" practice from Arcuri, A. and Briand, L., 'A
  Hitchhiker's Guide to Statistical Tests for Assessing Randomized
  Algorithms in Software Engineering', Software Testing, Verification and
  Reliability, 24(3), 2014, pp.219-250.
- Percentile bootstrap confidence intervals (Efron, B., 'Bootstrap Methods:
  Another Look at the Jackknife', Annals of Statistics, 7(1), 1979, pp.1-26;
  Efron, B. and Tibshirani, R.J., An Introduction to the Bootstrap, Chapman
  & Hall, 1993, ch.13-14), deterministic under a seed via ``random.Random``.
  A bias-correction-only variant is offered; full BCa (bias-corrected *and*
  accelerated) is NOT implemented -- see ``bootstrap_ci``.
- Sample quantiles by linear interpolation between order statistics
  (Hyndman, R.J. and Fan, Y., 'Sample Quantiles in Statistical Packages',
  The American Statistician, 50(4), 1996, pp.361-365, their "type 7", which
  is what R and numpy use by default).

All samples are validated: non-empty, numeric, finite, no NaN.
"""

from __future__ import annotations

import math
import random
import statistics
from dataclasses import dataclass
from typing import Callable, Sequence

__all__ = [
    "A12Result",
    "BootstrapCI",
    "Comparison",
    "Description",
    "HolmResult",
    "MannWhitneyResult",
    "a12_magnitude",
    "bootstrap_a12_ci",
    "bootstrap_contrast_ci",
    "bootstrap_ci",
    "compare",
    "describe",
    "holm_correction",
    "iqr",
    "mann_whitney_u",
    "median",
    "quantile",
    "vargha_delaney_a12",
]

Sample = Sequence[float]
Statistic = Callable[[Sample], float]

# Exact-enumeration cutoff for Mann-Whitney: the DP table used by
# `_exact_null_counts` costs roughly O(n1 * n2 * (n1 + n2)); at this cutoff
# (e.g. two groups of 20, 20*20=400) it still completes in well under a
# second in pure Python, which is what a bare-interpreter reproducibility
# target needs. Beyond it -- or whenever there are ties, since the exact
# recurrence assumes distinct values -- the normal approximation with tie
# correction is used instead. This mirrors the practical cutoffs used by
# stats packages (e.g. R's wilcox.test switches to the asymptotic method
# once ties are present or n grows large).
_EXACT_MAX_PRODUCT = 400


# --------------------------------------------------------------------------- #
# Validation and shared helpers
# --------------------------------------------------------------------------- #


def _validate_sample(sample: Sample, *, name: str = "sample") -> list[float]:
    if sample is None:
        raise ValueError(f"{name} must not be None")
    values = list(sample)
    if len(values) == 0:
        raise ValueError(f"{name} must not be empty")
    out: list[float] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{name} must contain only numeric values, got {value!r}")
        as_float = float(value)
        if math.isnan(as_float):
            raise ValueError(f"{name} must not contain NaN")
        if math.isinf(as_float):
            raise ValueError(f"{name} must not contain infinite values")
        out.append(as_float)
    return out


def _midranks(values: Sequence[float]) -> tuple[list[float], list[int]]:
    """Mid-ranks (1-based, average rank within tie groups) and tie-group sizes."""
    n = len(values)
    order = sorted(range(n), key=lambda i: values[i])
    ranks = [0.0] * n
    tie_sizes: list[int] = []
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg_rank
        tie_sizes.append(j - i + 1)
        i = j + 1
    return ranks, tie_sizes


def _normal_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _inv_norm_cdf(p: float) -> float:
    """Inverse standard normal CDF (quantile function).

    Peter Acklam's rational approximation (public domain; widely used in
    open-source statistics implementations), accurate to about 1.15e-9. Used
    only for the optional bias-correction bootstrap variant, so this
    approximation error is immaterial next to Monte Carlo resampling noise.
    """
    if p <= 0.0:
        return -math.inf
    if p >= 1.0:
        return math.inf
    a = [
        -3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02,
        1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00,
    ]
    b = [
        -5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02,
        6.680131188771972e01, -1.328068155288572e01,
    ]
    c = [
        -7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00,
        -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00,
    ]
    d = [
        7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00,
        3.754408661907416e00,
    ]
    p_low = 0.02425
    p_high = 1.0 - p_low
    if p < p_low:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if p <= p_high:
        q = p - 0.5
        r = q * q
        return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
            ((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0
        )
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
        (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
    )


def _quantile_sorted(sorted_values: Sequence[float], q: float) -> float:
    n = len(sorted_values)
    if n == 1:
        return float(sorted_values[0])
    h = (n - 1) * q
    lo = int(math.floor(h))
    hi = min(lo + 1, n - 1)
    frac = h - lo
    return sorted_values[lo] + frac * (sorted_values[hi] - sorted_values[lo])


# --------------------------------------------------------------------------- #
# Quantiles, median, IQR
# --------------------------------------------------------------------------- #


def quantile(sample: Sample, q: float) -> float:
    """Sample quantile by linear interpolation between order statistics.

    This is Hyndman & Fan's "type 7" (1996) -- the default in numpy
    (``numpy.percentile``, default ``interpolation='linear'``) and in R
    (``quantile(..., type = 7)``), chosen for cross-tool comparability.

    >>> quantile([1, 2, 3, 4], 0.5)
    2.5
    """
    values = _validate_sample(sample, name="sample")
    if not 0.0 <= q <= 1.0:
        raise ValueError(f"q must be within [0, 1], got {q}")
    return _quantile_sorted(sorted(values), q)


def median(sample: Sample) -> float:
    """The sample median (``quantile(sample, 0.5)``)."""
    return quantile(sample, 0.5)


def iqr(sample: Sample) -> float:
    """Interquartile range: ``quantile(sample, 0.75) - quantile(sample, 0.25)``."""
    return quantile(sample, 0.75) - quantile(sample, 0.25)


# --------------------------------------------------------------------------- #
# Mann-Whitney U
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class MannWhitneyResult:
    """Result of a two-sided Mann-Whitney U test.

    ``u`` is ``min(u1, u2)`` (the conventional tabled statistic); ``u1``/``u2``
    are the per-group statistics (``u1`` for ``x``, ``u2`` for ``y``). ``z``
    is ``None`` under the exact method, which does not use a normal
    approximation.
    """

    u: float
    u1: float
    u2: float
    n1: int
    n2: int
    p_two_sided: float
    method: str
    z: float | None
    has_ties: bool


def _exact_null_counts(n1: int, n2: int) -> list[int]:
    """Counts f(u; n1, n2) of the number of ways to obtain U1 = u for two
    samples of size n1, n2 with no ties, via the Mann-Whitney recurrence

        f(u, i, j) = f(u - j, i - 1, j) + f(u, i, j - 1)
        f(0, i, 0) = f(0, 0, j) = 1,  f(u, i, j) = 0 for u < 0 or u > i * j

    (Mann & Whitney 1947; see e.g. Gibbons, J.D. and Chakraborti, S.,
    Nonparametric Statistical Inference, 5th ed., 2010, sec. 6.2, for the
    recurrence written this way). Returns counts for u = 0 .. n1*n2; the sum
    of all counts equals C(n1 + n2, n1).
    """
    table: list[list[list[int]]] = [
        [[] for _ in range(n2 + 1)] for _ in range(n1 + 1)
    ]
    for i in range(n1 + 1):
        for j in range(n2 + 1):
            width = i * j + 1
            if i == 0 or j == 0:
                table[i][j] = [1] + [0] * (width - 1)
                continue
            prev_i = table[i - 1][j]
            prev_j = table[i][j - 1]
            row = [0] * width
            for u in range(width):
                total = 0
                v = u - j
                if 0 <= v < len(prev_i):
                    total += prev_i[v]
                if u < len(prev_j):
                    total += prev_j[u]
                row[u] = total
            table[i][j] = row
    return table[n1][n2]


def mann_whitney_u(x: Sample, y: Sample) -> MannWhitneyResult:
    """Two-sided Mann-Whitney U test of ``x`` vs ``y``.

    Uses the exact null distribution (via :func:`_exact_null_counts`) when
    there are no ties and ``n1 * n2 <= 400``; otherwise a normal
    approximation with continuity correction and a tie correction to the
    variance (mid-ranks; the tie term is ``sum(t**3 - t)`` over tie-group
    sizes ``t``, as in Hollander, Wolfe & Chicken 2014, eq. 4.8).

    >>> # Textbook example, n1=n2=3, no ties: x completely below y.
    >>> # Null distribution of U1 over the C(6,3)=20 equally likely rank
    >>> # assignments has P(U1=0) = 1/20 = 0.05 (only one assignment gives
    >>> # the samples no overlap at all), so the two-sided exact p is 0.10 --
    >>> # this is also the smallest achievable two-sided p at n1=n2=3.
    >>> result = mann_whitney_u([1, 2, 3], [4, 5, 6])
    >>> result.method
    'exact'
    >>> round(result.p_two_sided, 2)
    0.1
    """
    xs = _validate_sample(x, name="x")
    ys = _validate_sample(y, name="y")
    n1, n2 = len(xs), len(ys)
    combined = xs + ys
    ranks, tie_sizes = _midranks(combined)
    r1 = sum(ranks[:n1])
    u1 = r1 - n1 * (n1 + 1) / 2.0
    u2 = n1 * n2 - u1
    u = min(u1, u2)
    has_ties = any(t > 1 for t in tie_sizes)

    if not has_ties and n1 * n2 <= _EXACT_MAX_PRODUCT:
        counts = _exact_null_counts(n1, n2)
        total = sum(counts)
        u_floor = int(round(u))
        cumulative = sum(counts[: u_floor + 1])
        p = min(1.0, 2.0 * cumulative / total)
        return MannWhitneyResult(
            u=u, u1=u1, u2=u2, n1=n1, n2=n2, p_two_sided=p,
            method="exact", z=None, has_ties=False,
        )

    n = n1 + n2
    mean_u = n1 * n2 / 2.0
    tie_term = sum(t**3 - t for t in tie_sizes)
    variance = (n1 * n2 / 12.0) * ((n + 1) - tie_term / (n * (n - 1))) if n > 1 else 0.0
    if variance <= 0.0:
        z = 0.0
        p = 1.0
    else:
        sd = math.sqrt(variance)
        diff = u1 - mean_u
        correction = 0.5 if diff > 0 else (-0.5 if diff < 0 else 0.0)
        z = (diff - correction) / sd
        p = min(1.0, 2.0 * (1.0 - _normal_cdf(abs(z))))
    return MannWhitneyResult(
        u=u, u1=u1, u2=u2, n1=n1, n2=n2, p_two_sided=p,
        method="normal-approximation-with-tie-correction", z=z, has_ties=has_ties,
    )


# --------------------------------------------------------------------------- #
# Holm-Bonferroni correction
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class HolmResult:
    """Holm-Bonferroni step-down family-wise correction (Holm 1979).

    ``adjusted`` preserves the input order and is enforced monotone
    (non-decreasing in sorted-by-raw-p order), per the step-down procedure.
    Uniformly at least as powerful as plain Bonferroni on the same p-values
    (Holm's Theorem 1).

    docs/evaluation.md requires the correction family to be *per hypothesis*
    (H1..H5): call this once per hypothesis's set of p-values, never once
    across the whole results table.
    """

    pvalues: list[float]
    adjusted: list[float]

    def reject(self, alpha: float = 0.05) -> list[bool]:
        """Whether each (original-order) hypothesis is rejected at ``alpha``."""
        return [p <= alpha for p in self.adjusted]


def holm_correction(pvalues: Sequence[float]) -> HolmResult:
    """Holm-Bonferroni step-down correction over ``pvalues`` (one family).

    >>> # Worked example: three raw p-values.
    >>> r = holm_correction([0.01, 0.04, 0.03])
    >>> # sorted ascending: 0.01 (x3=0.03), 0.03 (x2=0.06), 0.04 (x1=0.04,
    >>> # but running max with 0.06 -> 0.06)
    >>> [round(v, 2) for v in r.adjusted]
    [0.03, 0.06, 0.06]
    """
    values = list(pvalues)
    if len(values) == 0:
        raise ValueError("pvalues must not be empty")
    for p in values:
        if isinstance(p, bool) or not isinstance(p, (int, float)) or math.isnan(p):
            raise ValueError(f"invalid p-value: {p!r}")
        if not 0.0 <= p <= 1.0:
            raise ValueError(f"p-value out of [0, 1]: {p!r}")
    m = len(values)
    order = sorted(range(m), key=lambda i: values[i])
    adjusted_sorted = [0.0] * m
    running_max = 0.0
    for rank, idx in enumerate(order):
        multiplier = m - rank
        candidate = multiplier * values[idx]
        running_max = max(running_max, candidate)
        adjusted_sorted[rank] = min(1.0, running_max)
    adjusted = [0.0] * m
    for rank, idx in enumerate(order):
        adjusted[idx] = adjusted_sorted[rank]
    return HolmResult(pvalues=values, adjusted=adjusted)


# --------------------------------------------------------------------------- #
# Vargha-Delaney A12
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class A12Result:
    a12: float
    n1: int
    n2: int
    magnitude: str


def a12_magnitude(a12: float) -> str:
    """Magnitude label for an A12 value, symmetric about 0.5.

    Thresholds as reported by Vargha & Delaney (2000) and used as the
    standard reporting convention by Arcuri & Briand (2014): negligible
    < 0.56, small < 0.64, medium < 0.71, otherwise large (mirrored below 0.5).
    """
    m = max(a12, 1.0 - a12)
    if m < 0.56:
        return "negligible"
    if m < 0.64:
        return "small"
    if m < 0.71:
        return "medium"
    return "large"


def vargha_delaney_a12(x: Sample, y: Sample) -> A12Result:
    """Vargha-Delaney A12 stochastic-superiority effect size of ``x`` over ``y``.

    ``A12 = (R1/n1 - (n1+1)/2) / n2`` where ``R1`` is the rank sum of ``x``
    in the pooled (mid-)ranking (Vargha & Delaney 2000, eq. 3). ``A12`` is
    the probability that a randomly drawn value from ``x`` exceeds a randomly
    drawn value from ``y``, plus half the probability of a tie.

    >>> vargha_delaney_a12([4, 5, 6], [1, 2, 3]).a12  # complete separation
    1.0
    >>> vargha_delaney_a12([1, 2, 3], [4, 5, 6]).a12  # complete separation, reversed
    0.0
    >>> vargha_delaney_a12([1, 2, 3], [1, 2, 3]).a12  # identical samples
    0.5
    """
    xs = _validate_sample(x, name="x")
    ys = _validate_sample(y, name="y")
    n1, n2 = len(xs), len(ys)
    ranks, _ = _midranks(xs + ys)
    r1 = sum(ranks[:n1])
    a12 = (r1 / n1 - (n1 + 1) / 2.0) / n2
    return A12Result(a12=a12, n1=n1, n2=n2, magnitude=a12_magnitude(a12))


# --------------------------------------------------------------------------- #
# Bootstrap confidence intervals
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class BootstrapCI:
    point_estimate: float
    lower: float
    upper: float
    confidence: float
    resamples: int
    seed: int
    method: str


def bootstrap_ci(
    sample: Sample,
    *,
    statistic: Statistic = median,
    confidence: float = 0.95,
    resamples: int = 10000,
    seed: int = 0,
    bias_corrected: bool = False,
) -> BootstrapCI:
    """Percentile bootstrap confidence interval for ``statistic(sample)``.

    Deterministic under ``seed`` (uses ``random.Random(seed)``, not a global
    RNG, so repeated calls with the same seed give bit-identical resamples).

    If ``bias_corrected`` is True, applies the bias-correction (``z0``) term
    of the BCa method (Efron & Tibshirani 1993, ch.14) but NOT the
    acceleration term -- i.e. this is *not* full BCa. That omission is
    deliberate (acceleration requires a jackknife pass this module does not
    implement) and is stated here rather than silently mislabelling the
    result as BCa; the method field is ``"bias-corrected-percentile"``, never
    ``"BCa"``.
    """
    values = _validate_sample(sample, name="sample")
    if not 0.0 < confidence < 1.0:
        raise ValueError(f"confidence must be within (0, 1), got {confidence}")
    if resamples < 1:
        raise ValueError("resamples must be >= 1")
    n = len(values)
    rng = random.Random(seed)
    point = float(statistic(values))
    boot_stats = [float(statistic([values[rng.randrange(n)] for _ in range(n)])) for _ in range(resamples)]
    boot_stats.sort()
    alpha = 1.0 - confidence

    if not bias_corrected:
        lower = _quantile_sorted(boot_stats, alpha / 2.0)
        upper = _quantile_sorted(boot_stats, 1.0 - alpha / 2.0)
        method = "percentile"
    else:
        prop_below = sum(1 for s in boot_stats if s < point) / resamples
        prop_below = min(max(prop_below, 1e-6), 1 - 1e-6)
        z0 = _inv_norm_cdf(prop_below)
        z_lo = _inv_norm_cdf(alpha / 2.0)
        z_hi = _inv_norm_cdf(1.0 - alpha / 2.0)
        p_lo = min(max(_normal_cdf(2 * z0 + z_lo), 0.0), 1.0)
        p_hi = min(max(_normal_cdf(2 * z0 + z_hi), 0.0), 1.0)
        lower = _quantile_sorted(boot_stats, p_lo)
        upper = _quantile_sorted(boot_stats, p_hi)
        method = "bias-corrected-percentile"

    return BootstrapCI(
        point_estimate=point, lower=lower, upper=upper,
        confidence=confidence, resamples=resamples, seed=seed, method=method,
    )


def bootstrap_a12_ci(
    x: Sample,
    y: Sample,
    *,
    confidence: float = 0.95,
    resamples: int = 10000,
    seed: int = 0,
) -> BootstrapCI:
    """Percentile bootstrap CI for the Vargha-Delaney A12 effect size.

    Resamples ``x`` and ``y`` independently (case resampling) each
    iteration and recomputes A12; see docs/evaluation.md, which requires
    effect sizes to be reported with confidence intervals.
    """
    xs = _validate_sample(x, name="x")
    ys = _validate_sample(y, name="y")
    n1, n2 = len(xs), len(ys)
    rng = random.Random(seed)
    point = vargha_delaney_a12(xs, ys).a12
    boot = []
    for _ in range(resamples):
        rx = [xs[rng.randrange(n1)] for _ in range(n1)]
        ry = [ys[rng.randrange(n2)] for _ in range(n2)]
        boot.append(vargha_delaney_a12(rx, ry).a12)
    boot.sort()
    alpha = 1.0 - confidence
    lower = _quantile_sorted(boot, alpha / 2.0)
    upper = _quantile_sorted(boot, 1.0 - alpha / 2.0)
    return BootstrapCI(
        point_estimate=point, lower=lower, upper=upper,
        confidence=confidence, resamples=resamples, seed=seed, method="percentile",
    )


def bootstrap_contrast_ci(
    treatment: Sample,
    reference: Sample,
    *,
    contrast: str = "ratio",
    statistic: Statistic = median,
    confidence: float = 0.95,
    resamples: int = 10000,
    seed: int = 0,
) -> BootstrapCI:
    """Percentile bootstrap CI for a two-sample contrast of ``statistic``.

    ``contrast`` is ``"ratio"`` (treatment / reference) or ``"difference"``
    (treatment - reference). Both samples are resampled independently each
    iteration (case resampling), exactly as :func:`bootstrap_a12_ci` does.

    This exists for the **non-inferiority and superiority decisions** the
    pre-registered analysis plan makes (docs/pre-registration.md). Those
    decisions are one-sided statements about a *contrast* -- "the treatment's
    p95 latency is not more than 1.5x the reference's" -- and a
    Mann-Whitney p-value cannot express them: a p-value tests whether the
    distributions differ, not whether they differ by less than a stated
    margin, and a non-significant p-value is emphatically not evidence of
    equivalence. The CI on the contrast is what answers the question asked.

    A ratio contrast requires a reference statistic that is non-zero, and
    raises rather than returning an infinity if any bootstrap replicate's
    reference statistic is zero -- a silent infinity would propagate into a
    verdict.
    """
    if contrast not in ("ratio", "difference"):
        raise ValueError(f"contrast must be 'ratio' or 'difference', got {contrast!r}")
    xs = _validate_sample(treatment, name="treatment")
    ys = _validate_sample(reference, name="reference")
    if not 0.0 < confidence < 1.0:
        raise ValueError(f"confidence must be within (0, 1), got {confidence}")
    if resamples < 1:
        raise ValueError("resamples must be >= 1")

    def combine(a: float, b: float) -> float:
        if contrast == "difference":
            return a - b
        if b == 0.0:
            raise ValueError(
                "ratio contrast is undefined for a reference statistic of zero; "
                "use contrast='difference' for a metric that can legitimately be zero"
            )
        return a / b

    n1, n2 = len(xs), len(ys)
    rng = random.Random(seed)
    point = combine(float(statistic(xs)), float(statistic(ys)))
    boot = []
    for _ in range(resamples):
        rx = [xs[rng.randrange(n1)] for _ in range(n1)]
        ry = [ys[rng.randrange(n2)] for _ in range(n2)]
        boot.append(combine(float(statistic(rx)), float(statistic(ry))))
    boot.sort()
    alpha = 1.0 - confidence
    return BootstrapCI(
        point_estimate=point,
        lower=_quantile_sorted(boot, alpha / 2.0),
        upper=_quantile_sorted(boot, 1.0 - alpha / 2.0),
        confidence=confidence, resamples=resamples, seed=seed, method="percentile",
    )


# --------------------------------------------------------------------------- #
# Summaries
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Description:
    n: int
    median: float
    median_ci: BootstrapCI
    p50: float
    p90: float
    p95: float
    p99: float
    iqr: float
    stdev: float
    minimum: float
    maximum: float


def describe(
    sample: Sample,
    *,
    confidence: float = 0.95,
    resamples: int = 10000,
    seed: int = 0,
) -> Description:
    """Summary of ``sample``: never a bare median (Hoefler & Belli, SC'15) --
    always paired with its bootstrap CI, plus percentiles and dispersion."""
    values = _validate_sample(sample, name="sample")
    med = median(values)
    med_ci = bootstrap_ci(values, statistic=median, confidence=confidence, resamples=resamples, seed=seed)
    sd = statistics.stdev(values) if len(values) > 1 else 0.0
    return Description(
        n=len(values), median=med, median_ci=med_ci,
        p50=quantile(values, 0.50), p90=quantile(values, 0.90),
        p95=quantile(values, 0.95), p99=quantile(values, 0.99),
        iqr=iqr(values), stdev=sd, minimum=min(values), maximum=max(values),
    )


@dataclass(frozen=True)
class Comparison:
    """The unit a results-table row is built from (docs/evaluation.md,
    'Method & rigour'): a Mann-Whitney test, an A12 effect size with its CI,
    and both medians with their CIs, for one (metric, scenario) comparison
    of ``label_x`` vs ``label_y``.
    """

    label_x: str
    label_y: str
    n1: int
    n2: int
    median_x: float
    median_x_ci: BootstrapCI
    median_y: float
    median_y_ci: BootstrapCI
    mann_whitney: MannWhitneyResult
    a12: A12Result
    a12_ci: BootstrapCI


def compare(
    x: Sample,
    y: Sample,
    label_x: str,
    label_y: str,
    *,
    confidence: float = 0.95,
    resamples: int = 10000,
    seed: int = 0,
) -> Comparison:
    """Build a :class:`Comparison` of ``x`` (``label_x``) vs ``y`` (``label_y``).

    Does not apply a multiple-comparison correction itself: Holm correction
    is a family-wide operation (see :func:`holm_correction`) applied across
    several ``Comparison``/``mann_whitney`` results by the caller (see
    ``report.py``), not per comparison.
    """
    xs = _validate_sample(x, name=label_x)
    ys = _validate_sample(y, name=label_y)
    mw = mann_whitney_u(xs, ys)
    a12 = vargha_delaney_a12(xs, ys)
    a12_ci = bootstrap_a12_ci(xs, ys, confidence=confidence, resamples=resamples, seed=seed)
    median_x_ci = bootstrap_ci(xs, statistic=median, confidence=confidence, resamples=resamples, seed=seed)
    median_y_ci = bootstrap_ci(ys, statistic=median, confidence=confidence, resamples=resamples, seed=seed)
    return Comparison(
        label_x=label_x, label_y=label_y, n1=len(xs), n2=len(ys),
        median_x=median(xs), median_x_ci=median_x_ci,
        median_y=median(ys), median_y_ci=median_y_ci,
        mann_whitney=mw, a12=a12, a12_ci=a12_ci,
    )
