"""Campaign 2's run matrix and draft plan v3 (ADR-0031): coherent with each
other, and no carried-over criterion moves a goalpost from v2."""

from __future__ import annotations

import collections
from pathlib import Path

from analysis.preregistration import load_plan
from harness.matrix import expand_plan, load_bundle

ROOT = Path(__file__).resolve().parents[2]
MATRIX = ROOT / "experiments" / "matrix"


def _bundle():
    return load_bundle(
        systems_path=MATRIX / "systems.json", scenarios_path=MATRIX / "scenarios.json",
        run_matrix_path=MATRIX / "run-matrix-campaign2.json", scenarios_dir=ROOT / "experiments" / "scenarios",
        injectors_path=ROOT / "experiments" / "scenarios" / "degradation-injectors.json",
    )


def test_the_campaign_two_matrix_expands_to_its_fixed_n_per_scenario() -> None:
    plan = expand_plan(_bundle(), seed=1)
    counts = collections.Counter((run.scenario, run.system) for run in plan)
    per_scenario = {}
    for (scenario, _system), n in counts.items():
        per_scenario.setdefault(scenario, set()).add(n)
    assert per_scenario == {
        "smart-city-1n-capacity-burst": {20}, "smart-city-1n-work-degradation": {26},
        "smart-city-1n-low-duty": {10}, "smart-city-1n-dropout-control": {10},
    }
    assert len(plan) == 314
    assert not _bundle().run_matrix.repetition_policy.adaptive


def test_scenarios_rotate_block_by_block() -> None:
    """No scenario is confined to particular days: block k of every scenario
    runs before block k+1 of any."""
    plan = expand_plan(_bundle(), seed=1)
    blocks = [run.block_index for run in plan]
    assert blocks == sorted(blocks)
    assert {run.scenario for run in plan if run.block_index == 0} == {
        "smart-city-1n-capacity-burst", "smart-city-1n-work-degradation",
        "smart-city-1n-low-duty", "smart-city-1n-dropout-control",
    }


def test_every_confirmatory_v3_criterion_is_runnable_in_the_matrix() -> None:
    plan = load_plan(MATRIX / "pre-registration-v3.json")
    cells = {(cell.scenario, cell.system) for cell in _bundle().run_matrix.cells}
    for criterion in plan.confirmatory():
        for scenario in criterion.scenarios:
            for arm in filter(None, (criterion.treatment, criterion.reference)):
                assert (scenario, arm) in cells, (criterion.id, scenario, arm)
    # Registered 24/10/2026 (docs/pre-registration.md, "Version 3").
    assert plan.registered_on == "24/10/2026" and len(plan.git_sha_at_registration) == 40


def test_no_carried_over_criterion_moves_a_goalpost() -> None:
    """docs/pre-registration.md: changing a margin or threshold, a reference
    arm or the primary arm would be moving the goalposts. v3 renames metrics
    and scenarios to what campaign 2 can measure, and changes nothing else."""
    v2 = {c.id: c for c in load_plan(MATRIX / "pre-registration.json").criteria}
    v3 = {c.id: c for c in load_plan(MATRIX / "pre-registration-v3.json").criteria}
    carried = [cid for cid in v3 if cid.endswith("-v3") and cid[:-3] in v2]
    assert len(carried) >= 10
    for cid in carried:
        old, new = v2[cid[:-3]], v3[cid]
        assert (new.kind, new.margin, new.treatment, new.reference, new.direction, new.status) == (
            old.kind, old.margin, old.treatment, old.reference, old.direction, old.status,
        ), cid


def test_the_low_duty_h4_criterion_is_exploratory_and_leaves_confirmatory_h4_alone() -> None:
    """ADR-0034: the cold-start regime is reported, not added to the
    confirmatory H4 criteria, whose intersection-union rule it would only
    make harder, and whose rule may not change."""
    v3 = {c.id: c for c in load_plan(MATRIX / "pre-registration-v3.json").criteria}
    low_duty = v3["H4-odte-low-duty-vs-vanilla-v3"]
    assert low_duty.status == "exploratory" and list(low_duty.scenarios) == ["smart-city-1n-low-duty"]
    assert low_duty.margin == v3["H4-odte-above-target-vs-vanilla-v3"].margin
    for cid in ("H4-odte-above-target-vs-vanilla-v3", "H4-odte-above-target-vs-strongest-reactive-v3"):
        assert list(v3[cid].scenarios) == ["smart-city-1n-capacity-burst", "smart-city-1n-work-degradation"]
