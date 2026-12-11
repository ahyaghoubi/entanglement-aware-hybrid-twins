"""Tests for the pre-registered analysis plan.

Two jobs. The first is the ordinary one: check that the decision rules decide
correctly, including the cases where they must refuse to decide.

The second is the one that makes pre-registration worth having at all --
checking that the committed plan is *coherent with the rest of the
repository*. A pre-registered criterion naming a metric nothing collects, a
system no overlay can deploy or a scenario the matrix does not contain is not
a plan; it is a wish. Those checks are here, and one of them currently fails
by design and is recorded as a known gap rather than skipped.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from analysis.io import RunRecord
from analysis.preregistration import (
    CONFIRMATORY,
    EXPLORATORY,
    MIN_N_PER_ARM,
    Criterion,
    PlanError,
    evaluate_criterion,
    evaluate_plan,
    load_plan,
)
from analysis.stats import bootstrap_contrast_ci

REPO_ROOT = Path(__file__).resolve().parents[2]
PLAN_PATH = REPO_ROOT / "experiments" / "matrix" / "pre-registration.json"


def _plan():
    return load_plan(PLAN_PATH)


def _record(system: str, scenario: str, metric: str, value: float, *, valid: bool = True, run: int = 0):
    return RunRecord(
        run_id=f"{system}-{scenario}-{metric}-{run}",
        system=system,
        scenario=scenario,
        seed=run,
        git_sha="0" * 12,
        started_at="2026-09-12T00:00:00Z",
        metrics={metric: value},
        fidelity={"valid": valid},
    )


def _arm(system: str, scenario: str, metric: str, values, *, valid: bool = True):
    return [_record(system, scenario, metric, v, valid=valid, run=i) for i, v in enumerate(values)]


# --------------------------------------------------------------------------- #
# The plan file itself
# --------------------------------------------------------------------------- #


def test_the_committed_plan_loads_and_is_non_trivial() -> None:
    plan = _plan()
    assert plan.version >= 1
    assert len(plan.confirmatory()) >= 5, "a plan that pre-registers almost nothing registers nothing"
    assert len(plan.git_sha_at_registration) == 40, (
        "the registration commit is what makes 'pre-registered' checkable rather than asserted"
    )
    if plan.version > 1:
        assert plan.amended_on and plan.amendment_reference
    assert all(len(c.scenarios) == len(set(c.scenarios)) for c in plan.criteria)


def test_every_criterion_carries_a_rationale() -> None:
    """A threshold with no recorded reasoning is a number somebody will later
    be unable to defend, which is precisely the situation pre-registration
    exists to prevent."""
    for criterion in _plan().criteria:
        assert len(criterion.rationale) > 120, criterion.id


def test_plan_rejects_unknown_keys_and_duplicate_ids() -> None:
    base = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
    bad = dict(base, margin_default=1.0)
    with pytest.raises(PlanError, match="unknown top-level key"):
        load_plan(bad)

    duped = dict(base, criteria=list(base["criteria"]) + [base["criteria"][0]])
    with pytest.raises(PlanError, match="duplicate criterion id"):
        load_plan(duped)


def test_a_threshold_criterion_may_not_name_a_reference_arm() -> None:
    with pytest.raises(PlanError, match="takes no reference arm"):
        Criterion(
            id="x", hypothesis="H2_adaptability", kind="threshold", metric="manual_interventions",
            direction="lower_is_better", treatment="ours-rule", reference="ktwin-vanilla",
            scenarios=("s",), margin=0, status=CONFIRMATORY, rationale="x" * 130,
        )


# --------------------------------------------------------------------------- #
# Coherence with the rest of the repository
# --------------------------------------------------------------------------- #


def test_every_pre_registered_system_exists_in_the_run_matrix() -> None:
    systems = {
        s["id"] for s in json.loads(
            (REPO_ROOT / "experiments" / "matrix" / "systems.json").read_text(encoding="utf-8")
        )["systems"]
    }
    for criterion in _plan().criteria:
        assert criterion.treatment in systems, f"{criterion.id}: unknown treatment"
        if criterion.reference is not None:
            assert criterion.reference in systems, f"{criterion.id}: unknown reference"


def test_every_pre_registered_scenario_exists_in_the_run_matrix() -> None:
    scenarios = {
        s["id"] for s in json.loads(
            (REPO_ROOT / "experiments" / "matrix" / "scenarios.json").read_text(encoding="utf-8")
        )["scenarios"]
    }
    for criterion in _plan().criteria:
        for scenario in criterion.scenarios:
            assert scenario in scenarios, f"{criterion.id}: unknown scenario {scenario!r}"


def test_a_contingent_scenario_is_only_ever_used_by_an_exploratory_criterion() -> None:
    """A confirmatory verdict must not depend on a phase the scope lock may
    cut (ADR-0006). If the edge phase is dropped, no confirmatory criterion
    may become unevaluable as a result."""
    contingent = {
        s["id"] for s in json.loads(
            (REPO_ROOT / "experiments" / "matrix" / "scenarios.json").read_text(encoding="utf-8")
        )["scenarios"] if s["contingent"]
    }
    for criterion in _plan().criteria:
        if criterion.status == CONFIRMATORY:
            overlap = contingent.intersection(criterion.scenarios)
            assert not overlap, f"{criterion.id} is confirmatory but depends on contingent {overlap}"


def test_which_pre_registered_metrics_the_harness_can_currently_collect() -> None:
    """CLOSED GAP, kept as an assertion so it cannot silently reopen.

    Pre-registering the plan on 12/09/2026 surfaced that the harness
    collected only four of the ten metrics the plan names -- the missing six
    being the whole of H2, H3 and H4, which is to say the thesis's own
    central claim had no evidence path at all.

    Five were implemented the same day. The sixth, `reaction_time`, was
    blocked on something real: it needs a degradation injector firing at a
    known instant, and experiments/scenarios/degradation-injectors.json was
    DEFINITION ONLY -- matrix.py loaded and validated the injectors, and no
    code executed them. The injectors were implemented on 13/09/2026
    (ADR-0018) and `missing_expected` is now empty, which is the statement
    that every pre-registered criterion has an evidence path.

    Anything that reappears here is a metric the plan requires and the
    harness cannot produce, which means a criterion that cannot be decided.
    """
    collected = {
        # Load and platform metrics
        "throughput", "intended_rate_hz", "latency_p50", "latency_p90", "latency_p95",
        "latency_p99", "cpu_used", "cost_proxy", "cpu_seconds_per_event",
        "dropped_iterations", "queue_depth_samples", "throughput_series",
        "first_window_discarded_seconds", "generator_cpu_fraction", "sut_cpu_fraction",
        "throttle_event_count",
        # Implemented 12/09/2026 to give the pre-registered plan an evidence path
        "odte_ge_target_fraction",          # H4, from per-interface ktwin_odte vs its own target
        "odte_ge_target_fraction_weakest",  # ADR-0008's weakest-link view, reported alongside
        "manual_tuning_actions",            # H3, counted from the arm's own overlay
        "manual_interventions",             # H2, from the operator intervention log
        "cold_start_to_serving_time",       # H3, from Kubernetes API pod timestamps
        "joules_per_event",                 # H5 secondary, from the RAPL counter delta
        # Implemented 13/09/2026 with the degradation injectors themselves
        "reaction_time",                    # H2, first change in workload pod count after the onset
    }
    missing_expected: set[str] = set()
    required = {c.metric for c in _plan().criteria}
    missing = required - collected
    assert missing == missing_expected, (
        "the set of pre-registered metrics the harness cannot collect has changed. If a metric "
        f"was implemented, remove it from missing_expected. Currently missing: {sorted(missing)}"
    )


def test_the_reaction_time_criterion_only_names_scenarios_that_inject_something() -> None:
    """`reaction_time` is measured against an injection instant, so a
    criterion evaluating it over a scenario that injects nothing would be
    decided on runs that structurally cannot produce the metric -- reported
    as "insufficient data" for a reason nobody would find.

    The burst scenario is deliberately admitted: its own step change in
    arrival rate is the stimulus, and it is registered here as the case where
    the reaction is to load rather than to a degradation. It is named
    explicitly so that admission is a decision rather than an oversight.
    """
    scenarios = {
        s["id"]: s for s in json.loads(
            (REPO_ROOT / "experiments" / "matrix" / "scenarios.json").read_text(encoding="utf-8")
        )["scenarios"]
    }
    for criterion in _plan().criteria:
        if criterion.metric != "reaction_time":
            continue
        for scenario_id in criterion.scenarios:
            scenario = scenarios[scenario_id]
            assert scenario["kind"] == "degradation" or scenario_id.endswith("-burst"), (
                f"{criterion.id} evaluates reaction_time over {scenario_id}, which injects nothing "
                f"and is not the burst scenario"
            )


# --------------------------------------------------------------------------- #
# Decision rules
# --------------------------------------------------------------------------- #


def _non_inferiority(margin: float, direction: str = "lower_is_better") -> Criterion:
    return Criterion(
        id="test-ni", hypothesis="H1_performance", kind="non_inferiority", metric="latency_p95",
        direction=direction, treatment="ours-rule", reference="over-provisioned",
        scenarios=("smart-city-1n-steady-ramp",), margin=margin, status=CONFIRMATORY,
        rationale="r" * 130, contrast="ratio",
    )


def test_non_inferiority_passes_when_the_treatment_is_comfortably_inside_the_margin() -> None:
    records = (
        _arm("ours-rule", "smart-city-1n-steady-ramp", "latency_p95", [21, 22, 20, 23, 21, 22])
        + _arm("over-provisioned", "smart-city-1n-steady-ramp", "latency_p95", [20, 20, 21, 19, 20, 20])
    )
    outcome = evaluate_criterion(records, _non_inferiority(1.5), resamples=2000)
    assert outcome.verdict == "pass"
    assert outcome.observed == pytest.approx(1.075, abs=0.05)


def test_non_inferiority_fails_when_the_treatment_is_outside_the_margin() -> None:
    """Twice the reference latency against a 1.5x margin: a clear failure,
    and the criterion must say so rather than hedging."""
    records = (
        _arm("ours-rule", "smart-city-1n-steady-ramp", "latency_p95", [40, 42, 41, 39, 43, 40])
        + _arm("over-provisioned", "smart-city-1n-steady-ramp", "latency_p95", [20, 20, 21, 19, 20, 20])
    )
    outcome = evaluate_criterion(records, _non_inferiority(1.5), resamples=2000)
    assert outcome.verdict == "fail"


def test_non_inferiority_fails_on_a_wide_interval_even_when_the_point_estimate_passes() -> None:
    """THE PROPERTY THIS WHOLE MODULE EXISTS FOR. A noisy treatment arm whose
    median ratio sits inside the margin, but whose CI upper bound does not,
    must FAIL -- the data do not establish non-inferiority. Deciding on the
    point estimate instead would turn 'we could not tell' into 'we passed'."""
    records = (
        # Median 23.5 against a reference median of 20 -- a ratio of 1.175,
        # comfortably inside the margin. But three of the eight runs are an
        # order of magnitude worse, so a bootstrap replicate's median often
        # lands among them and the interval runs far past 1.5.
        _arm("ours-rule", "smart-city-1n-steady-ramp", "latency_p95",
             [20, 21, 22, 23, 24, 90, 95, 100])
        + _arm("over-provisioned", "smart-city-1n-steady-ramp", "latency_p95",
               [20, 20, 21, 19, 20, 20, 20, 21])
    )
    outcome = evaluate_criterion(records, _non_inferiority(1.5), resamples=3000)
    assert outcome.interval is not None
    assert outcome.observed is not None and outcome.observed <= 1.5, "point estimate should look fine"
    assert outcome.interval.upper > 1.5
    assert outcome.verdict == "fail"


def test_higher_is_better_non_inferiority_orients_the_contrast_correctly() -> None:
    """Throughput: a treatment slightly ABOVE the reference must pass a 1.05
    margin, and one well below must fail. An inverted orientation would make
    the criterion reward exactly the wrong outcome."""
    better = (
        _arm("ours-rule", "smart-city-1n-steady-ramp", "throughput", [102, 103, 101, 104, 102, 103])
        + _arm("ktwin-vanilla", "smart-city-1n-steady-ramp", "throughput", [100, 100, 99, 101, 100, 100])
    )
    criterion = Criterion(
        id="t", hypothesis="H1_performance", kind="non_inferiority", metric="throughput",
        direction="higher_is_better", treatment="ours-rule", reference="ktwin-vanilla",
        scenarios=("smart-city-1n-steady-ramp",), margin=1.05, status=CONFIRMATORY,
        rationale="r" * 130,
    )
    assert evaluate_criterion(better, criterion, resamples=2000).verdict == "pass"

    worse = (
        _arm("ours-rule", "smart-city-1n-steady-ramp", "throughput", [70, 71, 69, 72, 70, 71])
        + _arm("ktwin-vanilla", "smart-city-1n-steady-ramp", "throughput", [100, 100, 99, 101, 100, 100])
    )
    assert evaluate_criterion(worse, criterion, resamples=2000).verdict == "fail"


def test_non_inferiority_detail_names_the_contrast_the_way_it_was_computed() -> None:
    """The seed-29092026 verdict read "ours-rule is 1.663 times the
    ktwin-vanilla value" for a throughput ratio that is reference/treatment,
    i.e. the opposite of what it says. The detail now names the ratio."""
    criterion = Criterion(
        id="t", hypothesis="H1_performance", kind="non_inferiority", metric="throughput",
        direction="higher_is_better", treatment="ours-rule", reference="ktwin-vanilla",
        scenarios=("smart-city-1n-steady-ramp",), margin=1.05, status=CONFIRMATORY,
        rationale="r" * 130,
    )
    worse = (
        _arm("ours-rule", "smart-city-1n-steady-ramp", "throughput", [70, 70, 70, 70, 70, 70])
        + _arm("ktwin-vanilla", "smart-city-1n-steady-ramp", "throughput", [100, 100, 100, 100, 100, 100])
    )
    detail = evaluate_criterion(worse, criterion, resamples=200).detail
    assert detail.startswith("ktwin-vanilla / ours-rule = 1.429, larger is worse")
    assert "ours-rule reaches 0.700 times the ktwin-vanilla value" in detail

    latency = (
        _arm("ours-rule", "smart-city-1n-steady-ramp", "latency_p95", [22] * 6)
        + _arm("over-provisioned", "smart-city-1n-steady-ramp", "latency_p95", [20] * 6)
    )
    detail = evaluate_criterion(latency, _non_inferiority(1.5), resamples=200).detail
    assert detail.startswith("ours-rule / over-provisioned = 1.100, larger is worse")
    assert "reaches" not in detail


def _superiority(margin: float) -> Criterion:
    return Criterion(
        id="test-sup", hypothesis="H4_odte", kind="superiority", metric="odte_ge_target_fraction",
        direction="higher_is_better", treatment="ours-rule", reference="ktwin-vanilla",
        scenarios=("smart-city-5n-device-dropout",), margin=margin, status=CONFIRMATORY,
        rationale="r" * 130,
    )


def test_superiority_passes_on_a_decisive_advantage() -> None:
    records = (
        _arm("ours-rule", "smart-city-5n-device-dropout", "odte_ge_target_fraction",
             [0.97, 0.98, 0.96, 0.99, 0.97, 0.98, 0.97, 0.98])
        + _arm("ktwin-vanilla", "smart-city-5n-device-dropout", "odte_ge_target_fraction",
               [0.41, 0.38, 0.44, 0.36, 0.40, 0.42, 0.39, 0.37])
    )
    outcome = evaluate_criterion(records, _superiority(0.64), resamples=2000)
    assert outcome.verdict == "pass"
    assert outcome.observed == pytest.approx(1.0)


def test_superiority_fails_on_a_marginal_advantage() -> None:
    """A statistically detectable but practically negligible edge must not
    count as beating the baseline: that is what the medium-effect threshold
    is for."""
    records = (
        _arm("ours-rule", "smart-city-5n-device-dropout", "odte_ge_target_fraction",
             [0.61, 0.58, 0.63, 0.55, 0.60, 0.57, 0.62, 0.59])
        + _arm("ktwin-vanilla", "smart-city-5n-device-dropout", "odte_ge_target_fraction",
               [0.60, 0.57, 0.59, 0.56, 0.58, 0.61, 0.55, 0.62])
    )
    assert evaluate_criterion(records, _superiority(0.64), resamples=2000).verdict == "fail"


def test_threshold_criterion_fails_on_a_single_violating_run() -> None:
    criterion = Criterion(
        id="t", hypothesis="H2_adaptability", kind="threshold", metric="manual_interventions",
        direction="lower_is_better", treatment="ours-rule", reference=None,
        scenarios=("smart-city-5n-device-dropout",), margin=0, status=CONFIRMATORY,
        rationale="r" * 130,
    )
    clean = _arm("ours-rule", "smart-city-5n-device-dropout", "manual_interventions", [0, 0, 0, 0, 0])
    assert evaluate_criterion(clean, criterion).verdict == "pass"

    one_bad = clean + _arm("ours-rule", "smart-city-5n-device-dropout", "manual_interventions", [1])
    assert evaluate_criterion(one_bad, criterion).verdict == "fail"


# --------------------------------------------------------------------------- #
# Refusing to decide
# --------------------------------------------------------------------------- #


def test_an_underpowered_cell_is_neither_a_pass_nor_a_fail() -> None:
    """An under-powered cell has not tested the hypothesis. Recording it as a
    failure would be as wrong as recording it as a success."""
    records = (
        _arm("ours-rule", "smart-city-1n-steady-ramp", "latency_p95", [21, 22])
        + _arm("over-provisioned", "smart-city-1n-steady-ramp", "latency_p95", [20, 20])
    )
    outcome = evaluate_criterion(records, _non_inferiority(1.5), resamples=500)
    assert outcome.verdict == "insufficient_data"
    assert str(MIN_N_PER_ARM) in outcome.detail


def test_invalid_runs_are_excluded_and_that_is_the_only_exclusion_rule() -> None:
    """A run excluded by a fidelity monitor does not count; nothing else may
    be excluded. Here the invalid runs would flip the verdict if counted."""
    valid = _arm("ours-rule", "smart-city-1n-steady-ramp", "latency_p95", [21, 22, 20, 23, 21, 22])
    invalid = _arm("ours-rule", "smart-city-1n-steady-ramp", "latency_p95",
                   [900, 950, 990], valid=False)
    reference = _arm("over-provisioned", "smart-city-1n-steady-ramp", "latency_p95",
                     [20, 20, 21, 19, 20, 20])
    with_invalid = evaluate_criterion(valid + invalid + reference, _non_inferiority(1.5), resamples=2000)
    without = evaluate_criterion(valid + reference, _non_inferiority(1.5), resamples=2000)
    assert with_invalid.verdict == without.verdict == "pass"
    assert with_invalid.n_treatment == 6, "invalid runs must not be counted into the arm"


def test_a_missing_metric_is_insufficient_data_not_a_silent_pass() -> None:
    """The harness omits an unmeasured metric entirely (ADR-0016). A criterion
    on a metric nobody collected must refuse to decide, not read the absence
    as compliance."""
    records = (
        _arm("ours-rule", "smart-city-1n-steady-ramp", "throughput", [1, 2, 3, 4, 5, 6])
        + _arm("over-provisioned", "smart-city-1n-steady-ramp", "throughput", [1, 2, 3, 4, 5, 6])
    )
    outcome = evaluate_criterion(records, _non_inferiority(1.5), resamples=500)
    assert outcome.verdict == "insufficient_data"


def test_evaluating_the_real_plan_against_no_data_decides_nothing() -> None:
    """The honest state today: the campaign has not run, so every criterion
    must come back undecided. A plan that produced verdicts from an empty
    record set would be producing them from nothing."""
    outcomes = evaluate_plan([], _plan(), resamples=200)
    assert len(outcomes) == len(_plan().criteria)
    assert {o.verdict for o in outcomes} == {"insufficient_data"}


# --------------------------------------------------------------------------- #
# The contrast bootstrap itself
# --------------------------------------------------------------------------- #


def test_contrast_bootstrap_is_deterministic_under_seed() -> None:
    a, b = [3.0, 4.0, 5.0, 6.0], [2.0, 2.5, 3.0, 3.5]
    first = bootstrap_contrast_ci(a, b, resamples=500, seed=7)
    second = bootstrap_contrast_ci(a, b, resamples=500, seed=7)
    assert (first.lower, first.point_estimate, first.upper) == (second.lower, second.point_estimate, second.upper)


def test_contrast_bootstrap_rejects_a_zero_reference_for_a_ratio() -> None:
    """A ratio against zero would be an infinity, and an infinity would
    propagate silently into a verdict."""
    with pytest.raises(ValueError, match="undefined for a reference statistic of zero"):
        bootstrap_contrast_ci([1.0, 2.0, 3.0], [0.0, 0.0, 0.0], contrast="ratio", resamples=100)
    difference = bootstrap_contrast_ci([1.0, 2.0, 3.0], [0.0, 0.0, 0.0], contrast="difference", resamples=100)
    assert difference.point_estimate == pytest.approx(2.0)


# --------------------------------------------------------------------------- #
# Scenario combination (plan v3)
# --------------------------------------------------------------------------- #


def _two_scenario(kind: str = "non_inferiority", combination: str = "intersection_union") -> Criterion:
    return Criterion(
        id="t-iu", hypothesis="H1_performance", kind=kind, metric="cost_proxy",
        direction="lower_is_better", treatment="ours-rule", reference="ktwin-vanilla",
        scenarios=("smart-city-1n-steady-ramp", "smart-city-1n-burst"), margin=1.1, status=CONFIRMATORY,
        rationale="r" * 130, contrast="ratio", scenario_combination=combination,
    )


def _mixed_records(extra_burst_runs: int):
    """Two scenarios at very different levels, equal within each scenario,
    with the treatment carrying extra burst runs: campaign 1's H1-cost shape."""
    ramp, burst = "smart-city-1n-steady-ramp", "smart-city-1n-burst"
    return (
        _arm("ours-rule", ramp, "cost_proxy", [500, 501, 499, 500, 502, 498])
        + _arm("ours-rule", burst, "cost_proxy", [200, 201, 199, 200, 202, 198] * (1 + extra_burst_runs))
        + _arm("ktwin-vanilla", ramp, "cost_proxy", [500, 500, 501, 499, 500, 501])
        + _arm("ktwin-vanilla", burst, "cost_proxy", [200, 200, 201, 199, 200, 201])
    )


def test_pooling_unbalanced_scenarios_fails_a_treatment_that_is_equal_in_each() -> None:
    """The v2 behaviour, kept for campaign 1's registered verdicts: an arm
    equal to its reference in every scenario fails once its run counts per
    scenario differ, because the pooled medians come from different mixes."""
    outcome = evaluate_criterion(_mixed_records(1), _two_scenario(combination="pooled"), resamples=500)
    assert outcome.verdict == "fail"


def test_intersection_union_decides_each_scenario_on_its_own_runs() -> None:
    outcome = evaluate_criterion(_mixed_records(1), _two_scenario(), resamples=500)
    assert outcome.verdict == "pass"
    assert [o.criterion.scenarios for o in outcome.per_scenario] == [
        ("smart-city-1n-steady-ramp",), ("smart-city-1n-burst",),
    ]
    assert all(o.verdict == "pass" for o in outcome.per_scenario)
    assert outcome.detail.startswith("every scenario must pass: smart-city-1n-steady-ramp PASS")
    assert outcome.to_json()["per_scenario"][1]["scenario"] == "smart-city-1n-burst"


def test_intersection_union_fails_if_any_scenario_fails_and_waits_if_any_lacks_data() -> None:
    ramp, burst = "smart-city-1n-steady-ramp", "smart-city-1n-burst"
    worse_in_burst = (
        _arm("ours-rule", ramp, "cost_proxy", [500] * 6) + _arm("ktwin-vanilla", ramp, "cost_proxy", [500] * 6)
        + _arm("ours-rule", burst, "cost_proxy", [300] * 6) + _arm("ktwin-vanilla", burst, "cost_proxy", [200] * 6)
    )
    failed = evaluate_criterion(worse_in_burst, _two_scenario(), resamples=500)
    assert failed.verdict == "fail"
    assert failed.interval is failed.per_scenario[1].interval

    short = (
        _arm("ours-rule", ramp, "cost_proxy", [500] * 6) + _arm("ktwin-vanilla", ramp, "cost_proxy", [500] * 6)
        + _arm("ours-rule", burst, "cost_proxy", [200] * 2) + _arm("ktwin-vanilla", burst, "cost_proxy", [200] * 6)
    )
    assert evaluate_criterion(short, _two_scenario(), resamples=500).verdict == "insufficient_data"


def test_an_unknown_scenario_combination_is_rejected() -> None:
    with pytest.raises(PlanError):
        _two_scenario(combination="averaged")


# --------------------------------------------------------------------------- #
# Plan v3: censoring, manipulation checks, registered resamples
# --------------------------------------------------------------------------- #


def _reaction_record(system: str, value: float | None, run: int, scenario: str = "s-burst") -> RunRecord:
    metrics = {"reaction_censored": 0.0 if value is not None else 1.0}
    if value is not None:
        metrics["reaction_time_s"] = value
    return RunRecord(run_id=f"{system}-{run}", system=system, scenario=scenario, seed=run, git_sha="0" * 12,
                     started_at="2026-10-05T00:00:00Z", metrics=metrics, fidelity={"valid": True})


def _reaction_criterion(censoring: bool = True) -> Criterion:
    return Criterion(
        id="h2-v3", hypothesis="H2_adaptability", kind="superiority", metric="reaction_time_s",
        direction="lower_is_better", treatment="ours-predictive", reference="keda-reactive-strongest",
        scenarios=("s-burst",), margin=0.56, status=CONFIRMATORY, rationale="r" * 130,
        censoring={"flag_metric": "reaction_censored", "horizon_seconds": {"s-burst": 150.0}} if censoring else None,
    )


def test_censored_runs_count_as_runs_and_rank_worst() -> None:
    """Dropping no-reaction runs (campaign 1) flattered the arm that reacted
    least: here the reference reacts fast when it reacts at all, but mostly
    does not. Dropped, it looks better; counted, it is clearly worse."""
    ours = [_reaction_record("ours-predictive", 40.0 + i, i) for i in range(8)]
    keda = ([_reaction_record("keda-reactive-strongest", 20.0 + i, 100 + i) for i in range(5)]
            + [_reaction_record("keda-reactive-strongest", None, 200 + i) for i in range(6)])
    dropped = evaluate_criterion(ours + keda, _reaction_criterion(censoring=False), resamples=500)
    counted = evaluate_criterion(ours + keda, _reaction_criterion(censoring=True), resamples=500)
    assert (dropped.n_treatment, dropped.n_reference) == (8, 5)
    assert (counted.n_treatment, counted.n_reference) == (8, 11)
    assert dropped.observed == pytest.approx(0.0)  # every reaction KEDA had was faster than ours
    assert counted.observed == pytest.approx(6 / 11)  # its 6 censored runs rank behind every one of ours


def test_a_censoring_horizon_must_cover_exactly_the_criterions_scenarios() -> None:
    with pytest.raises(PlanError):
        Criterion(
            id="x", hypothesis="H2_adaptability", kind="superiority", metric="reaction_time_s",
            direction="lower_is_better", treatment="a", reference="b", scenarios=("s1", "s2"), margin=0.56,
            status=CONFIRMATORY, rationale="r" * 130,
            censoring={"flag_metric": "reaction_censored", "horizon_seconds": {"s1": 100.0}},
        )


def _manipulation_plan(over: list[float], under: list[float]):
    payload = {
        "version": 3, "registered_on": "pending pilot", "git_sha_at_registration": "pending", "resamples": 600,
        "criteria": [
            {"id": "mc-positive-control", "hypothesis": "manipulation_check", "kind": "manipulation_check",
             "metric": "e2e_latency_ms_p95", "direction": "lower_is_better", "treatment": "over-provisioned",
             "reference": "under-provisioned", "scenarios": ["s-burst"], "margin": 0.8, "status": CONFIRMATORY,
             "rationale": "r" * 130},
            {"id": "h1-v3", "hypothesis": "H1_performance", "kind": "non_inferiority",
             "metric": "e2e_latency_ms_p95", "direction": "lower_is_better", "treatment": "ours-rule",
             "reference": "over-provisioned", "scenarios": ["s-burst"], "margin": 1.5, "status": CONFIRMATORY,
             "rationale": "r" * 130, "depends_on": ["mc-positive-control"]},
        ],
    }
    plan = load_plan(payload)
    records = (_arm("over-provisioned", "s-burst", "e2e_latency_ms_p95", over)
               + _arm("under-provisioned", "s-burst", "e2e_latency_ms_p95", under)
               + _arm("ours-rule", "s-burst", "e2e_latency_ms_p95", [21, 22, 20, 23, 21, 22]))
    return plan, records


def test_a_failed_positive_control_makes_dependent_criteria_not_testable() -> None:
    """Campaign 1's under- and over-provisioned tied, so nothing it compared
    was evidence; plan v3 says so instead of passing or failing."""
    plan, records = _manipulation_plan(over=[20, 21, 20, 22, 21, 20], under=[20, 21, 22, 20, 21, 21])
    outcomes = {o.criterion.id: o for o in evaluate_plan(records, plan, resamples=plan.resamples)}
    assert outcomes["mc-positive-control"].verdict == "fail"
    assert outcomes["h1-v3"].verdict == "not_testable"
    assert "it would have read: PASS" in outcomes["h1-v3"].detail
    plan, records = _manipulation_plan(over=[20, 21, 20, 22, 21, 20], under=[200, 210, 220, 205, 215, 230])
    outcomes = {o.criterion.id: o for o in evaluate_plan(records, plan, resamples=plan.resamples)}
    assert outcomes["mc-positive-control"].verdict == "pass"
    assert outcomes["h1-v3"].verdict == "pass"
    assert plan.resamples == 600


def test_the_stratified_variant_switches_only_multi_scenario_criteria() -> None:
    from analysis.report import stratified_plan

    plan = stratified_plan(_plan())
    for criterion in plan.criteria:
        expected = "intersection_union" if len(criterion.scenarios) > 1 else "pooled"
        assert criterion.scenario_combination == expected, criterion.id
    assert all(c.scenario_combination == "pooled" for c in _plan().criteria)  # the registered plan is untouched


def test_intersection_union_and_censoring_combine() -> None:
    """H2 v3 uses both; the first campaign 2 dry run found the parts failed
    validation because each kept the full horizon map."""
    criterion = Criterion(
        id="h2-iu", hypothesis="H2_adaptability", kind="superiority", metric="reaction_time_s",
        direction="lower_is_better", treatment="ours-predictive", reference="keda-reactive-strongest",
        scenarios=("s-burst", "s-degr"), margin=0.56, status=CONFIRMATORY, rationale="r" * 130,
        scenario_combination="intersection_union",
        censoring={"flag_metric": "reaction_censored", "horizon_seconds": {"s-burst": 150.0, "s-degr": 240.0}},
    )
    records = []
    for scenario in ("s-burst", "s-degr"):
        records += [_reaction_record("ours-predictive", 10.0 + i, i, scenario) for i in range(6)]
        records += [_reaction_record("keda-reactive-strongest", None, 50 + i, scenario) for i in range(6)]
    outcome = evaluate_criterion(records, criterion, resamples=300)
    assert outcome.verdict == "pass"
    assert [o.criterion.censoring["horizon_seconds"] for o in outcome.per_scenario] == [
        {"s-burst": 150.0}, {"s-degr": 240.0},
    ]
