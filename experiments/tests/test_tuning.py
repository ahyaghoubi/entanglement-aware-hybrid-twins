"""H3's manual_tuning_actions: the counting rule, its agreement with the real
overlays and the pre-registered expectations, and the analysis-time
correction of records the replaced rule counted (ADR-0028)."""

from __future__ import annotations

from pathlib import Path

import pytest

from analysis import tuning
from analysis.io import RunRecord
from analysis.report import render_verdicts

REPO_ROOT = Path(__file__).resolve().parents[2]
OVERLAYS = REPO_ROOT / "src" / "manifests" / "overlays"

RESET = "spec:\n  service:\n    autoScaling:\n      minScale: null\n      maxScale: 20\n"
PINNED = "spec:\n  service:\n    autoScaling:\n      minScale: 8\n      maxScale: 8\n"


def test_a_block_that_only_restores_the_upstream_default_is_not_a_decision() -> None:
    assert tuning.count_hand_chosen_bounds(RESET + "---\n" + RESET) == 0
    assert tuning.count_hand_chosen_bounds(PINNED + "---\n" + RESET) == 1


def test_any_bound_other_than_the_default_is_a_decision() -> None:
    ceiling = "spec:\n  service:\n    autoScaling:\n      minScale: null\n      maxScale: 10\n"
    floor_only = "spec:\n  service:\n    autoScaling:\n      minScale: 3\n"
    assert tuning.count_hand_chosen_bounds(ceiling) == 1
    assert tuning.count_hand_chosen_bounds(floor_only) == 1


def test_a_block_ends_at_the_next_line_that_is_not_inside_it() -> None:
    # A sibling key after the block must not be read as one of its bounds.
    text = "spec:\n  service:\n    autoScaling:\n      maxScale: 20\n    minScale: 5\n"
    assert tuning.count_hand_chosen_bounds(text) == 0


@pytest.mark.parametrize("system,expected", [
    ("ours-rule", 0), ("ours-predictive", 0), ("ktwin-vanilla", 0),
    ("keda-reactive-strongest", 0), ("published-forecast-reference", 0),
    ("over-provisioned", 6), ("under-provisioned", 6), ("all-microservice", 6),
    # ADR-0038 Decision 5: one hand-sized min-scale per loaded interface;
    # ADR-0040 loads two (parking spot and device).
    ("serverless-tuned", 2),
])
def test_the_real_overlays_give_the_pre_registered_counts(system: str, expected: int) -> None:
    """docs/pre-registration.md: 0 for ours-rule and ktwin-vanilla, 6 for each
    fixed-replica arm. Ties the rule to the generated files, so a change to
    the generator that the rule does not follow fails here, not in a verdict."""
    text = (OVERLAYS / system / "twin-interfaces.yaml").read_text()
    assert tuning.count_hand_chosen_bounds(text) == expected


def _record(system: str, value: float, detail: str | None, run: int = 0) -> RunRecord:
    scalars = {} if detail is None else {tuning.METRIC: {"name": tuning.METRIC, "detail": detail}}
    return RunRecord(
        run_id=f"{system}-{run}", system=system, scenario="s", seed=run, git_sha="0" * 12,
        started_at="2026-10-01T00:00:00Z", metrics={tuning.METRIC: value, "throughput": 1.0},
        fidelity={"valid": True, "collection": {"scalars": scalars}},
    )


def _legacy(path: str, count: int) -> str:
    return f"{count} interface(s) in {path} {tuning.LEGACY_DETAIL}, i.e. a replica count a human chose"


def test_a_legacy_record_is_recounted_and_the_original_is_left_alone() -> None:
    files = {"o/ours-rule.yaml": RESET * 1 + "---\n" + RESET, "o/fixed.yaml": PINNED + "---\n" + PINNED}
    original = [
        _record("ours-rule", 2.0, _legacy("o/ours-rule.yaml", 2), run=0),
        _record("ours-rule", 2.0, _legacy("o/ours-rule.yaml", 2), run=1),
        _record("over-provisioned", 2.0, _legacy("o/fixed.yaml", 2)),
    ]
    corrected, corrections = tuning.correct_records(original, files.get)
    assert [r.metrics[tuning.METRIC] for r in corrected] == [0.0, 0.0, 2.0]
    assert corrected[0].metrics["throughput"] == 1.0
    assert corrected[0].fidelity["corrections"] == [
        {"metric": tuning.METRIC, "recorded": 2.0, "corrected": 0.0, "reference": tuning.ADR},
    ]
    assert all(r.metrics[tuning.METRIC] == 2.0 for r in original)
    assert "corrections" not in original[0].fidelity
    assert [(c.system, c.runs, c.recorded, c.corrected) for c in corrections] == [
        ("ours-rule", 2, 2.0, 0.0), ("over-provisioned", 1, 2.0, 2.0),
    ]


def test_a_record_counted_by_the_current_rule_is_not_touched() -> None:
    current = _record("ours-rule", 0.0, "0 interface(s) in o.yaml set autoScaling bounds other than the upstream default")
    absent = _record("ours-rule", 6.0, None)
    corrected, corrections = tuning.correct_records([current, absent], lambda p: RESET)
    assert corrected == [current, absent]
    assert corrections == []


def test_a_file_that_no_longer_matches_the_record_is_reported_not_recounted() -> None:
    """If the overlay changed since the run, recounting it would answer a
    different question. The value stays as recorded and says why."""
    record = _record("ours-rule", 6.0, _legacy("o.yaml", 6))
    corrected, corrections = tuning.correct_records([record], {"o.yaml": RESET}.get)
    assert corrected == [record]
    assert corrections[0].corrected is None
    assert "1 autoScaling blocks, not the recorded 6" in corrections[0].problem

    corrected, corrections = tuning.correct_records([record], lambda p: None)
    assert corrected == [record]
    assert corrections[0].problem == "o.yaml not readable"


def test_the_verdict_prints_each_correction_and_how_to_undo_it() -> None:
    text = render_verdicts(
        [], plan_registered_on="12/09/2026", plan_sha="5732ac2d0c0e",
        corrections=[
            tuning.TuningCorrection("ours-rule", "o.yaml", 40, 6.0, 0.0),
            tuning.TuningCorrection("ktwin-vanilla", "v.yaml", 30, 6.0, None, "v.yaml not readable"),
        ],
    )
    assert "## Corrections applied at analysis time" in text
    assert "`--no-corrections`" in text and tuning.ADR in text
    assert "| `ours-rule` | 40 | 6 | 0 | `o.yaml` |" in text
    assert "_not corrected: v.yaml not readable_" in text
    assert "Corrections applied" not in render_verdicts([], plan_registered_on="x", plan_sha="y")


def test_the_verdict_names_seed_dependent_criteria() -> None:
    stable = render_verdicts([], plan_registered_on="x", plan_sha="y",
                             seed_stability={"a": ("pass",) * 5}, seeds=(0, 1, 2, 3, 4))
    assert "Every verdict is the same under bootstrap seeds 0, 1, 2, 3, 4." in stable
    unstable = render_verdicts([], plan_registered_on="x", plan_sha="y",
                               seed_stability={"H1-cost": ("fail", "pass", "pass", "pass", "pass")},
                               seeds=(0, 1, 2, 3, 4))
    assert "| `H1-cost` | fail, pass, pass, pass, pass |" in unstable


def test_the_verdict_header_names_the_plan_file_actually_used() -> None:
    """Campaign 2's verdicts.md named pre-registration.json (v2) while
    computed from v3 (docs/bring-up-log.md, 03/11/2026)."""
    text = render_verdicts([], plan_registered_on="x", plan_sha="y", plan_version=3,
                           plan_path="experiments/matrix/pre-registration-v3.json")
    assert "Thresholds are from `experiments/matrix/pre-registration-v3.json`" in text
