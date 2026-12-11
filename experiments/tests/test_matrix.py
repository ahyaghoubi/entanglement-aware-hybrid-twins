"""Tests for harness.matrix: loading/validation of experiments/matrix/*.json
and experiments/scenarios/*.json, and deterministic plan expansion.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.matrix import MatrixBundle, MatrixError, expand_plan, load_bundle

REPO_ROOT = Path(__file__).resolve().parents[2]
MATRIX_DIR = REPO_ROOT / "experiments" / "matrix"
SCENARIOS_DIR = REPO_ROOT / "experiments" / "scenarios"


# --------------------------------------------------------------------------- #
# The real shipped files load and validate
# --------------------------------------------------------------------------- #


def _load_real_bundle() -> MatrixBundle:
    return load_bundle(
        systems_path=MATRIX_DIR / "systems.json",
        scenarios_path=MATRIX_DIR / "scenarios.json",
        run_matrix_path=MATRIX_DIR / "run-matrix.json",
        scenarios_dir=SCENARIOS_DIR,
        injectors_path=SCENARIOS_DIR / "degradation-injectors.json",
    )


def test_real_matrix_files_load_and_validate() -> None:
    bundle = _load_real_bundle()
    # nine from docs/evaluation.md, plus serverless-tuned (ADR-0038)
    assert len(bundle.systems) == 10
    # 8 campaign-1 scenarios, 5 for campaign 2 (ADR-0029) and 1 for
    # campaign 3 (ADR-0036), 2 for campaign 4 (ADR-0040: the device's
    # calibration staircase and the shared-budget scenario); the campaign-1
    # run matrix still names only the first 8.
    assert len(bundle.scenarios) == 16
    assert len(bundle.run_matrix.cells) == 64
    assert bundle.run_matrix.repetition_policy.minimum_per_cell == 10
    assert bundle.run_matrix.interleaving.pattern == "ABBA"
    # workload and injector registries loaded and cross-referenced with no error
    assert "smart-city-1n" in bundle.workloads
    assert "smart-city-5n" in bundle.workloads
    assert "manufacturing-machine-twin" in bundle.workloads
    assert "device-dropout" in bundle.injectors
    assert "network-latency-loss" in bundle.injectors


def test_real_matrix_contingent_systems_and_scenarios() -> None:
    bundle = _load_real_bundle()
    contingent_systems = [s for s in bundle.systems.values() if s.contingent]
    contingent_scenarios = [s for s in bundle.scenarios.values() if s.contingent]
    # Both external reference points are contingent: the OpenTwins-style system and the
    # published Prophet+LSTM forecasting reference (docs/evaluation.md baselines 4 and 6,
    # both "if time allows"; ADR-0011 keeps the second time-permitting).
    assert [s.id for s in contingent_systems] == [
        "opentwins-external",
        "published-forecast-reference",
    ]
    assert [s.id for s in contingent_scenarios] == [
        "smart-city-5n-steady-ramp", "smart-city-5n-burst",
        "smart-city-5n-diurnal-replay", "smart-city-5n-device-dropout",
        "smart-city-1n-edge-latency-loss",
        # calibration only (ADR-0029): never in a default expansion or a criterion
        "smart-city-1n-capacity-pilot",
        # calibration only (ADR-0040 Decision 6.1)
        "smart-city-1n-device-capacity-pilot",
    ]


def test_real_matrix_expansion_default_excludes_contingent() -> None:
    bundle = _load_real_bundle()
    plan = expand_plan(bundle, seed=42)
    systems_used = {run.system for run in plan}
    scenarios_used = {run.scenario for run in plan}
    assert "opentwins-external" not in systems_used
    assert "published-forecast-reference" not in systems_used
    assert "smart-city-1n-edge-latency-loss" not in scenarios_used
    assert "smart-city-5n-diurnal-replay" not in scenarios_used
    # 3 active scenarios x 7 active systems x >=10 reps
    assert len(plan) >= 3 * 7 * 10


def test_real_matrix_expansion_can_include_contingent() -> None:
    bundle = _load_real_bundle()
    plan = expand_plan(bundle, seed=42, include_contingent_systems=True, include_contingent_scenarios=True)
    systems_used = {run.system for run in plan}
    scenarios_used = {run.scenario for run in plan}
    assert "opentwins-external" in systems_used
    assert "smart-city-1n-edge-latency-loss" in scenarios_used


# --------------------------------------------------------------------------- #
# Small synthetic fixtures for targeted schema/behaviour tests
# --------------------------------------------------------------------------- #


def _write(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload))


def _minimal_systems(tmp_path: Path, *, extra_key: bool = False) -> Path:
    system_a = {
        "id": "system-a", "label": "System A", "role": "baseline", "contingent": False,
        "selects": {"manifests": [], "flags": {}},
    }
    system_b = {
        "id": "system-b", "label": "System B", "role": "sut", "contingent": False,
        "selects": {"manifests": [], "flags": {}},
    }
    system_c_contingent = {
        "id": "system-c", "label": "System C", "role": "baseline", "contingent": True,
        "selects": {"manifests": [], "flags": {}},
    }
    if extra_key:
        system_a["totally_unknown_key"] = "boom"
    path = tmp_path / "systems.json"
    _write(path, {"version": 1, "systems": [system_a, system_b, system_c_contingent]})
    return path


def _minimal_scenarios(tmp_path: Path, *, dangling_workload: bool = False, contingent_scenario: bool = False) -> Path:
    scenario_a = {
        "id": "scenario-a", "kind": "load_shape", "label": "Scenario A",
        "workload": "does-not-exist" if dangling_workload else "test-workload",
        "contingent": False, "duration_seconds": 60,
        "arrival_rate_profile": {"type": "ramp", "start_rate_hz": 1.0, "end_rate_hz": 2.0, "shape": "linear"},
        "degradation_injector": None,
        "seed_policy": {"shared_within_ab_pair": True, "vary_across_blocks": True},
        "serves": {"rqs": ["RQ2"], "hypotheses": ["H1"]},
        "generator": {"http": None, "queue": None},
    }
    scenario_b_contingent = {
        "id": "scenario-b", "kind": "degradation", "label": "Scenario B (contingent)",
        "workload": "test-workload", "contingent": True, "duration_seconds": 60,
        "arrival_rate_profile": None,
        "degradation_injector": {"ref": "device-dropout", "onset_seconds": 10, "duration_seconds": 10},
        "seed_policy": {"shared_within_ab_pair": True, "vary_across_blocks": True},
        "serves": {"rqs": ["RQ1"], "hypotheses": ["H4"]},
        "generator": {"http": None, "queue": None},
    }
    scenarios = [scenario_a]
    if contingent_scenario:
        scenarios.append(scenario_b_contingent)
    path = tmp_path / "scenarios.json"
    _write(path, {"version": 1, "scenarios": scenarios})
    return path


def _minimal_run_matrix(tmp_path: Path, cells: list[dict], *, minimum_per_cell: int = 4) -> Path:
    path = tmp_path / "run-matrix.json"
    _write(
        path,
        {
            "version": 1,
            "repetition_policy": {
                "minimum_per_cell": minimum_per_cell, "adaptive": True,
                "convergence_targets": {"median": 0.1}, "maximum_per_cell": 40,
            },
            "interleaving": {"pattern": "ABBA", "description": "test fixture"},
            "cells": cells,
        },
    )
    return path


def _minimal_workload_dir(tmp_path: Path) -> Path:
    workload_dir = tmp_path / "scenarios"
    workload_dir.mkdir()
    _write(
        workload_dir / "test-workload.json",
        {
            "id": "test-workload", "label": "Test workload", "neighbourhoods": 1,
            "twin_interfaces": [
                {"name": "thing", "direction": "pt_to_dt", "desired_timeliness_td_seconds": 1.0,
                 "nominal_update_period_seconds": 1.0},
            ],
        },
    )
    _write(
        workload_dir / "degradation-injectors.json",
        {"injectors": [{"id": "device-dropout", "type": "device_dropout", "label": "Device drop-out"}]},
    )
    return workload_dir


def test_unknown_top_level_key_is_rejected(tmp_path: Path) -> None:
    systems_path = _minimal_systems(tmp_path, extra_key=True)
    with pytest.raises(MatrixError, match="unknown key"):
        load_bundle(
            systems_path=systems_path,
            scenarios_path=_minimal_scenarios(tmp_path),
            run_matrix_path=_minimal_run_matrix(
                tmp_path, [{"id": "scenario-a__system-a", "system": "system-a", "scenario": "scenario-a"}]
            ),
        )


def test_dangling_system_reference_is_rejected(tmp_path: Path) -> None:
    cells = [{"id": "scenario-a__ghost-system", "system": "ghost-system", "scenario": "scenario-a"}]
    with pytest.raises(MatrixError, match="unknown system"):
        load_bundle(
            systems_path=_minimal_systems(tmp_path),
            scenarios_path=_minimal_scenarios(tmp_path),
            run_matrix_path=_minimal_run_matrix(tmp_path, cells),
        )


def test_dangling_scenario_reference_is_rejected(tmp_path: Path) -> None:
    cells = [{"id": "ghost-scenario__system-a", "system": "system-a", "scenario": "ghost-scenario"}]
    with pytest.raises(MatrixError, match="unknown scenario"):
        load_bundle(
            systems_path=_minimal_systems(tmp_path),
            scenarios_path=_minimal_scenarios(tmp_path),
            run_matrix_path=_minimal_run_matrix(tmp_path, cells),
        )


def test_dangling_workload_reference_is_rejected(tmp_path: Path) -> None:
    cells = [{"id": "scenario-a__system-a", "system": "system-a", "scenario": "scenario-a"}]
    with pytest.raises(MatrixError, match="unknown workload"):
        load_bundle(
            systems_path=_minimal_systems(tmp_path),
            scenarios_path=_minimal_scenarios(tmp_path, dangling_workload=True),
            run_matrix_path=_minimal_run_matrix(tmp_path, cells),
            scenarios_dir=_minimal_workload_dir(tmp_path),
        )


def test_contingent_systems_excluded_when_flagged_off_and_included_when_on(tmp_path: Path) -> None:
    cells = [
        {"id": "scenario-a__system-a", "system": "system-a", "scenario": "scenario-a"},
        {"id": "scenario-a__system-c", "system": "system-c", "scenario": "scenario-a"},
    ]
    bundle = load_bundle(
        systems_path=_minimal_systems(tmp_path),
        scenarios_path=_minimal_scenarios(tmp_path),
        run_matrix_path=_minimal_run_matrix(tmp_path, cells, minimum_per_cell=2),
    )
    excluded_plan = expand_plan(bundle, seed=1)
    assert "system-c" not in {r.system for r in excluded_plan}

    included_plan = expand_plan(bundle, seed=1, include_contingent_systems=True)
    assert "system-c" in {r.system for r in included_plan}


def test_repetition_minimum_of_ten_enforced(tmp_path: Path) -> None:
    cells = [
        {"id": "scenario-a__system-a", "system": "system-a", "scenario": "scenario-a"},
        {"id": "scenario-a__system-b", "system": "system-b", "scenario": "scenario-a"},
    ]
    bundle = load_bundle(
        systems_path=_minimal_systems(tmp_path),
        scenarios_path=_minimal_scenarios(tmp_path),
        run_matrix_path=_minimal_run_matrix(tmp_path, cells, minimum_per_cell=10),
    )
    plan = expand_plan(bundle, seed=7)
    counts: dict[str, int] = {}
    for run in plan:
        counts[run.cell_id] = counts.get(run.cell_id, 0) + 1
    assert counts, "expected at least one active cell"
    assert all(count >= 10 for count in counts.values())


def test_expansion_from_a_seed_is_deterministic(tmp_path: Path) -> None:
    cells = [
        {"id": "scenario-a__system-a", "system": "system-a", "scenario": "scenario-a"},
        {"id": "scenario-a__system-b", "system": "system-b", "scenario": "scenario-a"},
    ]
    bundle = load_bundle(
        systems_path=_minimal_systems(tmp_path),
        scenarios_path=_minimal_scenarios(tmp_path),
        run_matrix_path=_minimal_run_matrix(tmp_path, cells, minimum_per_cell=6),
    )
    plan_1 = expand_plan(bundle, seed=99)
    plan_2 = expand_plan(bundle, seed=99)
    assert plan_1 == plan_2

    plan_other_seed = expand_plan(bundle, seed=100)
    # A different seed must be allowed to (and, with two systems, will)
    # produce a different run-id ordering/seed assignment somewhere.
    assert plan_1 != plan_other_seed


def test_interleaving_really_alternates_arms_abba(tmp_path: Path) -> None:
    cells = [
        {"id": "scenario-a__system-a", "system": "system-a", "scenario": "scenario-a"},
        {"id": "scenario-a__system-b", "system": "system-b", "scenario": "scenario-a"},
    ]
    bundle = load_bundle(
        systems_path=_minimal_systems(tmp_path),
        scenarios_path=_minimal_scenarios(tmp_path),
        run_matrix_path=_minimal_run_matrix(tmp_path, cells, minimum_per_cell=2),
    )
    plan = expand_plan(bundle, seed=3)
    # minimum_per_cell=2 with 2 systems -> exactly one ABBA block of 4 runs.
    assert len(plan) == 4
    block = [run.system for run in plan]
    first, second, third, fourth = block
    assert first == fourth, "A/B/B/A: first and last position must be the same arm"
    assert second == third, "A/B/B/A: the two middle positions must be the same arm"
    assert first != second, "A/B/B/A: the two arms must actually differ"
    assert {first, second} == {"system-a", "system-b"}


def test_interleaving_across_multiple_blocks_each_block_is_abba(tmp_path: Path) -> None:
    cells = [
        {"id": "scenario-a__system-a", "system": "system-a", "scenario": "scenario-a"},
        {"id": "scenario-a__system-b", "system": "system-b", "scenario": "scenario-a"},
    ]
    bundle = load_bundle(
        systems_path=_minimal_systems(tmp_path),
        scenarios_path=_minimal_scenarios(tmp_path),
        run_matrix_path=_minimal_run_matrix(tmp_path, cells, minimum_per_cell=10),
    )
    plan = expand_plan(bundle, seed=11)
    assert len(plan) == 20  # 5 blocks of 4 (2 systems x 2 appearances per block)
    for block_start in range(0, len(plan), 4):
        block = plan[block_start : block_start + 4]
        systems = [r.system for r in block]
        assert systems[0] == systems[3]
        assert systems[1] == systems[2]
        assert systems[0] != systems[1]
        # every run within one block shares the same arrival-sequence seed
        assert len({r.seed for r in block}) == 1


def test_only_cell_filters_the_plan(tmp_path: Path) -> None:
    cells = [
        {"id": "scenario-a__system-a", "system": "system-a", "scenario": "scenario-a"},
        {"id": "scenario-a__system-b", "system": "system-b", "scenario": "scenario-a"},
    ]
    bundle = load_bundle(
        systems_path=_minimal_systems(tmp_path),
        scenarios_path=_minimal_scenarios(tmp_path),
        run_matrix_path=_minimal_run_matrix(tmp_path, cells, minimum_per_cell=4),
    )
    plan = expand_plan(bundle, seed=5, only_cell="scenario-a__system-a")
    assert plan
    assert all(run.cell_id == "scenario-a__system-a" for run in plan)


def test_only_accepts_several_cells_and_a_higher_minimum_extends_by_whole_blocks(tmp_path: Path) -> None:
    cells = [
        {"id": "scenario-a__system-a", "system": "system-a", "scenario": "scenario-a"},
        {"id": "scenario-a__system-b", "system": "system-b", "scenario": "scenario-a"},
    ]
    bundle = load_bundle(
        systems_path=_minimal_systems(tmp_path),
        scenarios_path=_minimal_scenarios(tmp_path),
        run_matrix_path=_minimal_run_matrix(tmp_path, cells, minimum_per_cell=4),
    )
    key = lambda r: (r.run_id, r.seed, r.block_index, r.position_in_block)  # noqa: E731
    base = expand_plan(bundle, seed=5)
    extended = expand_plan(bundle, seed=5, minimum_override=6)
    # ADR-0027: an adaptive round appends one block; earlier blocks are untouched.
    assert [key(r) for r in extended[: len(base)]] == [key(r) for r in base]
    assert {r.block_index for r in extended[len(base):]} == {base[-1].block_index + 1}
    both = expand_plan(bundle, seed=5, only_cell="scenario-a__system-a, scenario-a__system-b")
    assert [key(r) for r in both] == [key(r) for r in base]
