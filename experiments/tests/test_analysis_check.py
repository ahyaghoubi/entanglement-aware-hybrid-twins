"""The notifier's per-record analysis check: what it flags, what it lets pass."""

from __future__ import annotations

from pathlib import Path

from analysis.preregistration import load_plan
from notify import analysis_check as ac

PLAN = Path(__file__).resolve().parents[1] / "matrix" / "pre-registration-v3.json"


def _record(**metrics) -> dict:
    return {
        "run_id": "smart-city-1n-capacity-burst__over-provisioned__rep001",
        "scenario": "smart-city-1n-capacity-burst",
        "system": "over-provisioned",
        "metrics": metrics,
        "fidelity": {"valid": True, "collection": {"scalars": {
            "reaction_time_s": {"detail": "censored: no persistent scale-out above 24 within 150s of the onset"},
            "e2e_latency_ms_p95": {"detail": "no completion histogram samples in 1792824061..1792825861"},
        }}},
    }


def test_a_needed_metric_missing_without_a_benign_reason_is_flagged_without_numbers() -> None:
    plan = load_plan(PLAN)
    problems = ac.missing_metrics(_record(odte_ge_target_fraction=0.5, reaction_censored=1.0), plan)
    assert any("e2e_latency_ms_p95" in p for p in problems)
    assert not any(ch.isdigit() for p in problems for ch in p.split(": ", 1)[1])


def test_a_censored_reaction_is_not_a_missing_metric() -> None:
    plan = load_plan(PLAN)
    needed = {c.metric for c in plan.criteria
              if "smart-city-1n-capacity-burst" in c.scenarios and "over-provisioned" in (c.treatment, c.reference)}
    record = _record(**{m: 1.0 for m in needed if m != "reaction_time_s"})
    assert ac.missing_metrics(record, plan) == []


def test_a_pipeline_crash_is_reported_not_raised(tmp_path, monkeypatch) -> None:
    import analysis.io as io
    import analysis.preregistration as prereg

    def boom(*a, **k):
        raise KeyError("metric 12.5")

    monkeypatch.setattr(io, "load_run_records", lambda path: [])
    monkeypatch.setattr(prereg, "evaluate_plan", boom)
    problems = ac.check(tmp_path, PLAN, [])
    assert len(problems) == 1 and "crashed: KeyError" in problems[0] and "12" not in problems[0]


PLAN_V4 = Path(__file__).resolve().parents[1] / "matrix" / "pre-registration-v4.json"


def _c3_record(system: str, **metrics) -> dict:
    return {
        "run_id": f"smart-city-1n-sustained-overload__{system}__rep001",
        "scenario": "smart-city-1n-sustained-overload",
        "system": system,
        "metrics": metrics,
        "fidelity": {"valid": True, "collection": {"scalars": {}}},
    }


def test_a_valid_ours_rule_run_that_never_switched_is_flagged_without_numbers() -> None:
    plan = load_plan(PLAN_V4)
    problems = ac.failed_manipulation_checks(_c3_record("ours-rule", eac_switches_to_microservice=0.0), plan)
    assert len(problems) == 1 and "MC-controller-switched-v4" in problems[0]
    assert not any(ch.isdigit() for ch in problems[0].split(": ", 1)[1].replace("v4", ""))


def test_a_switch_or_another_arm_passes_and_the_exploratory_revert_is_not_a_check() -> None:
    plan = load_plan(PLAN_V4)
    assert ac.failed_manipulation_checks(
        _c3_record("ours-rule", eac_switches_to_microservice=1.0, eac_switches_to_serverless=0.0), plan) == []
    assert ac.failed_manipulation_checks(_c3_record("ktwin-vanilla", eac_switches_to_microservice=0.0), plan) == []


def test_check_reports_a_failed_manipulation_check_for_a_new_record(tmp_path, monkeypatch) -> None:
    import json

    import analysis.io as io
    import analysis.preregistration as prereg

    (tmp_path / "r.json").write_text(json.dumps(_c3_record("ours-rule", eac_switches_to_microservice=0.0)))
    monkeypatch.setattr(io, "load_run_records", lambda path: [])
    monkeypatch.setattr(prereg, "evaluate_plan", lambda *a, **k: None)
    monkeypatch.setattr(ac, "missing_metrics", lambda record, plan: [])
    problems = ac.check(tmp_path, PLAN_V4, ["r.json"])
    assert problems == [p for p in problems if "MC-controller-switched-v4" in p] and len(problems) == 1
