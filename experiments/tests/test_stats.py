"""Known-answer tests for analysis.stats.

These check the implementation against hand-computable or independently
verifiable answers, not just internal self-consistency.
"""

from __future__ import annotations

import math
import random

import pytest

from analysis.stats import (
    a12_magnitude,
    bootstrap_ci,
    holm_correction,
    mann_whitney_u,
    median,
    vargha_delaney_a12,
)

# --------------------------------------------------------------------------- #
# Mann-Whitney U: exact method, textbook example
# --------------------------------------------------------------------------- #


def test_mann_whitney_exact_textbook_example_n1_n2_3() -> None:
    """x = [1,2,3], y = [4,5,6]: complete separation, n1=n2=3, no ties.

    By hand: pooling and ranking gives ranks 1..6 to x=[1,2,3] and y=[4,5,6]
    respectively, so U1 = R1 - n1(n1+1)/2 = 6 - 6 = 0 and U2 = 9.

    Enumerating the null distribution of U1 over all C(6,3) = 20 equally
    likely ways to assign the 6 pooled ranks to the two groups of size 3
    (Mann & Whitney's own combinatorial argument): U1 = 0 only when x gets
    ranks {1,2,3} exactly, i.e. 1 of the 20 arrangements, so
    P(U1 = 0) = 1/20 = 0.05, and by the symmetry of U1 about n1*n2/2 = 4.5,
    the two-sided exact p-value is 2 * 0.05 = 0.10.
    """
    result = mann_whitney_u([1, 2, 3], [4, 5, 6])
    assert result.method == "exact"
    assert result.u1 == 0.0
    assert result.u2 == 9.0
    assert result.u == 0.0
    assert result.p_two_sided == pytest.approx(0.10)
    assert result.z is None


def test_mann_whitney_exact_2v2_full_enumeration() -> None:
    """x=[1,2], y=[3,4]: n1=n2=2, C(4,2)=6 equally likely arrangements.

    By hand: the 6 arrangements of ranks {1,2,3,4} into two pairs give U1
    values {0, 0, 1, 1, 2, 3} -- wait, enumerate properly: the 6 unordered
    splits of {1,2,3,4} into two pairs (x-ranks, y-ranks) are
    ({1,2},{3,4}) U1=0, ({1,3},{2,4}) U1=1, ({1,4},{2,3}) U1=2,
    ({2,3},{1,4}) U1=2, ({2,4},{1,3}) U1=3, ({3,4},{1,2}) U1=4.
    So U1 in {0,1,2,2,3,4}, each arrangement equally likely (1/6).
    Here x=[1,2] gets ranks {1,2} exactly (complete separation), so U1=0,
    P(U1<=0) = 1/6, two-sided p = 2/6 = 0.3333...
    """
    result = mann_whitney_u([1, 2], [3, 4])
    assert result.method == "exact"
    assert result.u1 == 0.0
    assert result.p_two_sided == pytest.approx(1 / 3)


# --------------------------------------------------------------------------- #
# Tie handling
# --------------------------------------------------------------------------- #


def test_ties_force_normal_approximation_method() -> None:
    x = [1, 1, 2, 2, 3]
    y = [1, 2, 3, 3, 4]
    result = mann_whitney_u(x, y)
    assert result.has_ties is True
    assert result.method == "normal-approximation-with-tie-correction"
    assert result.z is not None


def test_tie_corrected_variance_differs_from_uncorrected() -> None:
    """Heavy ties: the tie-corrected normal-approximation variance must
    differ from the uncorrected (no-tie) formula, and our z-score must be
    the one computed from the *corrected* variance.
    """
    x = [5, 5, 5, 5, 6]
    y = [5, 5, 5, 6, 7]
    n1, n2 = len(x), len(y)
    n = n1 + n2

    result = mann_whitney_u(x, y)
    assert result.has_ties is True

    # Uncorrected variance (as if there were no ties at all).
    uncorrected_variance = n1 * n2 * (n + 1) / 12.0

    # Reconstruct the corrected variance from tie-group sizes by hand: x has
    # four 5s and one 6; y has three 5s, one 6, one 7. Pooled: 5 appears
    # 4+3=7 times, 6 appears 1+1=2 times, 7 appears once -> tie groups
    # [7, 2, 1] (7+2+1=10=n1+n2, consistent).
    tie_sizes = [7, 2, 1]
    tie_term = sum(t**3 - t for t in tie_sizes)
    corrected_variance = (n1 * n2 / 12.0) * ((n + 1) - tie_term / (n * (n - 1)))

    assert corrected_variance != pytest.approx(uncorrected_variance)
    assert corrected_variance < uncorrected_variance  # ties always reduce variance

    # The implementation's z must match a z computed from the corrected
    # variance with continuity correction, not the uncorrected one.
    mean_u = n1 * n2 / 2.0
    diff = result.u1 - mean_u
    correction = 0.5 if diff > 0 else (-0.5 if diff < 0 else 0.0)
    expected_z_corrected = (diff - correction) / math.sqrt(corrected_variance)
    expected_z_uncorrected = (diff - correction) / math.sqrt(uncorrected_variance)

    assert result.z == pytest.approx(expected_z_corrected)
    assert result.z != pytest.approx(expected_z_uncorrected)


# --------------------------------------------------------------------------- #
# Vargha-Delaney A12: known answers
# --------------------------------------------------------------------------- #


def test_a12_perfect_separation_is_1_or_0() -> None:
    assert vargha_delaney_a12([4, 5, 6], [1, 2, 3]).a12 == pytest.approx(1.0)
    assert vargha_delaney_a12([1, 2, 3], [4, 5, 6]).a12 == pytest.approx(0.0)


def test_a12_identical_samples_is_0_5() -> None:
    result = vargha_delaney_a12([1, 2, 3, 4], [1, 2, 3, 4])
    assert result.a12 == pytest.approx(0.5)
    assert result.magnitude == "negligible"


def test_a12_hand_computed_mixed_case() -> None:
    """x=[1,2,3], y=[2,3,4]. Pooled sorted values: 1,2,2,3,3,4.

    Mid-ranks: 1 -> 1; the two 2s -> (2+3)/2 = 2.5 each; the two 3s ->
    (4+5)/2 = 4.5 each; 4 -> 6.

    x's ranks are {1, 2.5, 4.5} (one 1, one 2, one 3), so
    R1 = 1 + 2.5 + 4.5 = 8, and
    A12 = (R1/n1 - (n1+1)/2) / n2 = (8/3 - 2) / 3 = (2/3) / 3 = 2/9.
    """
    result = vargha_delaney_a12([1, 2, 3], [2, 3, 4])
    assert result.a12 == pytest.approx(2 / 9)


@pytest.mark.parametrize(
    "a12,expected",
    [
        (0.5, "negligible"),
        (0.55, "negligible"),
        (0.56, "small"),
        (0.63, "small"),
        (0.64, "medium"),
        (0.70, "medium"),
        (0.71, "large"),
        (0.95, "large"),
        (0.45, "negligible"),  # symmetric about 0.5
        (0.44, "small"),
        (0.29, "large"),
    ],
)
def test_a12_magnitude_thresholds(a12: float, expected: str) -> None:
    assert a12_magnitude(a12) == expected


# --------------------------------------------------------------------------- #
# Holm-Bonferroni correction
# --------------------------------------------------------------------------- #


def test_holm_worked_example_known_adjusted_values() -> None:
    """Raw p-values [0.01, 0.04, 0.03], m=3.

    Sorted ascending: 0.01 (rank1, x3=0.03), 0.03 (rank2, x2=0.06),
    0.04 (rank3, x1=0.04, but running-max with the prior 0.06 gives 0.06).
    So adjusted, in sorted order: [0.03, 0.06, 0.06]; mapped back to the
    original order [0.01, 0.04, 0.03] -> [0.03, 0.06, 0.06].
    """
    result = holm_correction([0.01, 0.04, 0.03])
    assert result.adjusted == pytest.approx([0.03, 0.06, 0.06])


def test_holm_adjusted_values_are_monotone_in_sorted_order() -> None:
    rng = random.Random(7)
    pvalues = [rng.random() for _ in range(12)]
    result = holm_correction(pvalues)
    order = sorted(range(len(pvalues)), key=lambda i: pvalues[i])
    sorted_adjusted = [result.adjusted[i] for i in order]
    assert sorted_adjusted == sorted(sorted_adjusted)


def test_holm_uniformly_more_powerful_than_bonferroni() -> None:
    rng = random.Random(11)
    for _trial in range(20):
        m = rng.randint(2, 10)
        pvalues = [rng.random() * 0.3 for _ in range(m)]
        holm = holm_correction(pvalues)
        bonferroni = [min(1.0, m * p) for p in pvalues]
        for holm_p, bonf_p in zip(holm.adjusted, bonferroni):
            assert holm_p <= bonf_p + 1e-12


def test_holm_reject_matches_alpha_threshold() -> None:
    result = holm_correction([0.001, 0.20, 0.60])
    rejected = result.reject(alpha=0.05)
    assert rejected == [p <= 0.05 for p in result.adjusted]


# --------------------------------------------------------------------------- #
# Bootstrap CI: determinism and coverage
# --------------------------------------------------------------------------- #


def test_bootstrap_ci_deterministic_under_seed() -> None:
    sample = [3.1, 4.5, 2.2, 8.0, 5.5, 1.1, 9.9, 6.6]
    ci_a = bootstrap_ci(sample, resamples=500, seed=123)
    ci_b = bootstrap_ci(sample, resamples=500, seed=123)
    assert ci_a == ci_b

    ci_c = bootstrap_ci(sample, resamples=500, seed=124)
    assert ci_c.lower != ci_a.lower or ci_c.upper != ci_a.upper


def test_bootstrap_ci_approximate_coverage_on_known_distribution() -> None:
    """Monte Carlo coverage check: repeatedly sample from a population with
    a known median (integers 1..100, median 50.5), bootstrap a 95% CI on
    each sample's median, and check the population median falls inside the
    CI close to 95% of the time.

    Resamples kept modest (400) and trial count modest (60) to keep the
    test fast; Monte Carlo noise at 60 trials means we only assert coverage
    is "reasonably close" to nominal (>= 0.80), not exactly 0.95.
    """
    population = list(range(1, 101))
    true_median = 50.5
    rng = random.Random(42)
    trials = 60
    hits = 0
    for trial in range(trials):
        sample = [rng.choice(population) for _ in range(30)]
        ci = bootstrap_ci(sample, statistic=median, resamples=400, seed=trial, confidence=0.95)
        if ci.lower <= true_median <= ci.upper:
            hits += 1
    coverage = hits / trials
    assert coverage >= 0.80, f"observed coverage {coverage} far below nominal 0.95"


# --------------------------------------------------------------------------- #
# The n=3 fact docs/evaluation.md rests on
# --------------------------------------------------------------------------- #


def test_n3_minimum_achievable_two_sided_p_is_0_10() -> None:
    """docs/evaluation.md: "with n=3 per group the smallest achievable
    two-sided Mann-Whitney p is 0.10 -- significance is mathematically
    impossible at n=3". This is why analysis.adaptive exists.

    The smallest possible p occurs at complete separation (every value in
    one group below every value in the other): U1=0 (or, symmetrically,
    U2=0). No arrangement of 3-vs-3 data can produce a smaller two-sided
    exact p-value than this.
    """
    result = mann_whitney_u([1, 2, 3], [10, 20, 30])
    assert result.method == "exact"
    assert result.u == 0.0
    assert result.p_two_sided == pytest.approx(0.10)

    # Also true for a *tied* extreme separation with the normal approximation
    # disabled by using values that are still distinct: any complete
    # separation, not just this particular one, hits the same floor.
    result2 = mann_whitney_u([-5, -4, -3], [100, 200, 300])
    assert result2.p_two_sided == pytest.approx(0.10)

    # 0.05 (or anything smaller) is unreachable at n1=n2=3: complete
    # separation is the single most extreme outcome, and it already gives
    # p=0.10, so no alpha below 0.10 can ever be reached one-sided-doubled.
    assert result.p_two_sided >= 0.10 - 1e-12


# --------------------------------------------------------------------------- #
# scipy cross-check (skipped cleanly if scipy is unavailable)
# --------------------------------------------------------------------------- #


def test_scipy_cross_check_exact_no_ties() -> None:
    scipy_stats = pytest.importorskip("scipy.stats")
    rng = random.Random(99)
    for _trial in range(8):
        n1, n2 = rng.randint(3, 8), rng.randint(3, 8)
        # Draw from a continuous distribution so ties are (essentially) never
        # produced, letting both our exact method and scipy's exact method run.
        x = [rng.uniform(0, 100) for _ in range(n1)]
        y = [rng.uniform(0, 100) for _ in range(n2)]
        ours = mann_whitney_u(x, y)
        theirs = scipy_stats.mannwhitneyu(x, y, alternative="two-sided", method="exact")
        assert ours.method == "exact"
        assert ours.u1 == pytest.approx(theirs.statistic)
        assert ours.p_two_sided == pytest.approx(theirs.pvalue, abs=1e-9)


def test_scipy_cross_check_with_ties() -> None:
    scipy_stats = pytest.importorskip("scipy.stats")
    rng = random.Random(100)
    for _trial in range(8):
        n1, n2 = rng.randint(10, 20), rng.randint(10, 20)
        # Small integer range guarantees heavy ties.
        x = [rng.choice([1, 2, 3, 4, 5]) for _ in range(n1)]
        y = [rng.choice([1, 2, 3, 4, 5]) for _ in range(n2)]
        ours = mann_whitney_u(x, y)
        theirs = scipy_stats.mannwhitneyu(x, y, alternative="two-sided", method="asymptotic")
        assert ours.has_ties is True
        assert ours.u1 == pytest.approx(theirs.statistic)
        assert ours.p_two_sided == pytest.approx(theirs.pvalue, abs=1e-6)
