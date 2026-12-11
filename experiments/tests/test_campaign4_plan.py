"""Campaign 4's run matrix and draft plan v5 (ADR-0038 to ADR-0040): coherent
with each other, gated on the manipulation checks, and no margin new to v5."""

from __future__ import annotations

import collections
from pathlib import Path

from analysis.preregistration import load_plan
from harness.matrix import expand_plan, load_bundle

ROOT = Path(__file__).resolve().parents[2]
MATRIX = ROOT / "experiments" / "matrix"
BUDGET = "smart-city-1n-shared-budget"
CONTROL = "smart-city-1n-sustained-overload"


def _bundle():
    return load_bundle(
        systems_path=MATRIX / "systems.json", scenarios_path=MATRIX / "scenarios.json",
        run_matrix_path=MATRIX / "run-matrix-campaign4.json", scenarios_dir=ROOT / "experiments" / "scenarios",
        injectors_path=ROOT / "experiments" / "scenarios" / "degradation-injectors.json",
    )


def test_the_campaign_four_matrix() -> None:
    plan = expand_plan(_bundle(), seed=1)
    counts = collections.Counter((run.scenario, run.system) for run in plan)
    expected = {(BUDGET, arm): 20 for arm in ("ours-rule", "ktwin-vanilla", "serverless-tuned", "all-microservice")}
    expected.update({(CONTROL, arm): 10 for arm in ("ours-rule", "ktwin-vanilla")})
    assert counts == expected
    assert not _bundle().run_matrix.repetition_policy.adaptive


def test_the_budget_scenario_has_a_budget_and_the_control_has_none() -> None:
    scenarios = _bundle().scenarios
    assert scenarios[BUDGET].cpu_budget and not scenarios[BUDGET].placeholders
    assert scenarios[CONTROL].cpu_budget is None


def test_every_confirmatory_v5_criterion_is_runnable_and_gated() -> None:
    plan = load_plan(MATRIX / "pre-registration-v5.json")
    cells = {(cell.scenario, cell.system) for cell in _bundle().run_matrix.cells}
    checks = {c.id for c in plan.criteria if c.hypothesis == "manipulation_check"}
    assert checks == {"MC-reference-stressed-v5", "MC-controller-switched-v5", "MC-negative-control-no-switch-v5"}
    for criterion in plan.confirmatory():
        for scenario in criterion.scenarios:
            for arm in filter(None, (criterion.treatment, criterion.reference)):
                assert (scenario, arm) in cells, (criterion.id, scenario, arm)
        if criterion.hypothesis != "manipulation_check":
            assert criterion.depends_on and set(criterion.depends_on) <= checks, criterion.id
    assert plan.resamples == 10000


def test_no_v5_margin_is_new() -> None:
    """Designed after campaigns 2 and 3 were read: every v5 margin must be one
    an earlier plan or ADR-0017 already registered for that kind of contrast."""
    known = {c.margin for version in (3, 4) for c in load_plan(MATRIX / f"pre-registration-v{version}.json").criteria}
    known |= {1.1, 1.02, 0.0, 0.95}  # ADR-0017 cost 1.10; v4's 0.02 H4 margin as a ratio; MC bounds
    for criterion in load_plan(MATRIX / "pre-registration-v5.json").criteria:
        assert criterion.margin in known, (criterion.id, criterion.margin)
