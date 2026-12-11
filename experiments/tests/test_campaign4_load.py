"""Campaign 4's load (ADR-0040 Decisions 2 to 4): several loaded interfaces in
one publisher, the device's calibration staircase, the shared-budget scenario,
the budget rule, and the harness passing the budget to apply.sh.

The first test is the guard on campaigns 2 and 3: every existing scenario's
schedule, compared second by second against a verbatim copy of the
publisher's single-interface code as it stood at 2778344, must not change.
"""

from __future__ import annotations

import importlib.util
import json
import math
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from campaign import pilot
from harness import budget, run as run_module
from harness.matrix import (
    MatrixError, PlannedRun, SystemDef, load_bundle, load_scenarios, loaded_interfaces, primary_loaded_interface,
)
from harness.runner import CompletedCommand, DryRunRunner

ROOT = Path(__file__).resolve().parents[2]
MATRIX = ROOT / "experiments/matrix"
SCENARIOS = ROOT / "experiments/scenarios"
PARKING, DEVICE = "ngsi-ld-city-parkingspot", "ngsi-ld-city-device"


def _publisher():
    path = ROOT / "experiments/configs/mqtt-replay/smart_city.py"
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location("smart_city_c4_test_module", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _raw_scenarios() -> dict[str, dict]:
    return {s["id"]: s for s in json.loads((MATRIX / "scenarios.json").read_text())["scenarios"]}


def _inventory() -> dict:
    return json.loads((SCENARIOS / "smart-city-1n-instances.json").read_text())


# --------------------------------------------------------------------------- #
# The single-interface schedule is unchanged (campaigns 2 and 3)
# --------------------------------------------------------------------------- #

# Verbatim from experiments/configs/mqtt-replay/smart_city.py at 2778344.
def _old_due_instances(rate_at_second, inventory, cadence, second):
    grouped = {}
    for item in inventory["items"]:
        interface = item["spec"]["interface"]
        if interface in cadence["interfaces"] and interface != "ngsi-ld-city-parkingspot":
            grouped.setdefault(interface, []).append(item["metadata"]["name"])
    due = []
    for interface, names in sorted(grouped.items()):
        names.sort()
        period = int(cadence["interfaces"][interface]["nominal_period_seconds"])
        if period < len(names):
            raise ValueError
        for index, name in enumerate(names):
            phase = (index * period) // len(names)
            if second % period == phase:
                due.append(name)
    return due


def _old_identities(rate_at_second, inventory, cadence, profile, second, duration,
                    *, dropout_start=0, dropout_seconds=0, dropout_fraction=0.2, seed=0):
    parking = sorted(
        item["metadata"]["name"] for item in inventory["items"]
        if item["spec"]["interface"] == "ngsi-ld-city-parkingspot"
    )
    wanted = round(sum(rate_at_second(profile, s, duration) for s in range(second + 1)))
    previous = round(sum(rate_at_second(profile, s, duration) for s in range(second)))
    count = wanted - previous
    due = _old_due_instances(rate_at_second, inventory, cadence, second)
    scheduled_count = len(due)
    if profile.get("rate_is_load_only"):
        scheduled_count, count = 0, count
    elif scheduled_count > count:
        raise ValueError
    if dropout_seconds and dropout_start <= second < dropout_start + dropout_seconds:
        droppable = {
            item["metadata"]["name"] for item in inventory["items"]
            if item["spec"]["interface"] == "ngsi-ld-city-streetlight"
        }
        dropped = set(sorted(droppable)[:round(len(droppable) * dropout_fraction)])
        due = [name for name in due if name not in dropped]
    return due + [parking[(seed + second + index) % len(parking)] for index in range(count - scheduled_count)]


def _old_second(publisher, inventory, cadence, scenario, profile, second, *, seed, injections):
    queue_cfg = scenario["generator"]["queue"]
    base_work_ms = queue_cfg.get("work_ms")
    load_interface = queue_cfg.get("load_interface", "ngsi-ld-city-parkingspot")
    by_name = {item["metadata"]["name"]: item["spec"]["interface"] for item in inventory["items"]}
    work_ms = publisher.work_ms_at(base_work_ms, second, start=injections["work_scale_start"],
                                   seconds=injections["work_scale_seconds"], factor=injections["work_scale_factor"])
    names = _old_identities(
        publisher.rate_at_second, inventory, cadence, profile, second, int(scenario["duration_seconds"]),
        dropout_start=injections["dropout_start"], dropout_seconds=injections["dropout_seconds"],
        dropout_fraction=0.2, seed=seed,
    )
    return [(n, work_ms if work_ms is not None and by_name[n] == load_interface else None) for n in names]


def _smart_city_scenarios():
    return [s for s in _raw_scenarios().values()
            if (s["generator"].get("queue") or {}).get("tool") == "smart-city-mqtt"
            and "load_interfaces" not in s["generator"]["queue"]]


@pytest.mark.parametrize("scenario", _smart_city_scenarios(), ids=lambda s: s["id"])
def test_every_single_interface_scenario_publishes_exactly_as_before(scenario) -> None:
    publisher = _publisher()
    inventory = _inventory()
    cadence = json.loads((ROOT / scenario["generator"]["queue"].get(
        "config", "experiments/scenarios/smart-city-cadence.json")).read_text())
    duration = int(scenario["duration_seconds"])
    specs, legacy = publisher.load_specs(scenario)
    assert legacy and len(specs) == 1
    variants = [
        dict(dropout_start=0, dropout_seconds=0, work_scale_start=0, work_scale_seconds=0, work_scale_factor=1.0),
        dict(dropout_start=60, dropout_seconds=120, work_scale_start=30, work_scale_seconds=200, work_scale_factor=2.0),
    ]
    seconds = sorted(set(range(0, min(duration, 120))) | set(range(0, duration, 37)) | {duration - 1})
    for injections in variants:
        for seed in (0, 24102026):
            for second in seconds:
                new = publisher.plan_second(
                    inventory, cadence, specs, legacy, second, duration, seed=seed, dropout_fraction=0.2,
                    **injections,
                )
                old = _old_second(publisher, inventory, cadence, scenario, scenario["arrival_rate_profile"],
                                  second, seed=seed, injections=injections)
                assert new == old, (scenario["id"], second, seed, injections)


def test_a_single_interface_lead_in_is_unchanged() -> None:
    publisher = _publisher()
    scenario = _raw_scenarios()["smart-city-1n-sustained-overload"]
    cadence = json.loads((SCENARIOS / "smart-city-cadence-c2.json").read_text())
    specs, legacy = publisher.load_specs(scenario)
    held_old = publisher.lead_in_profile(scenario["arrival_rate_profile"], 3300, cadence, 120)
    held_new = publisher.lead_in_profile(specs[0].profile, 3300, cadence, 120)
    assert held_old == held_new and legacy


# --------------------------------------------------------------------------- #
# Several loaded interfaces
# --------------------------------------------------------------------------- #


def _schedule(scenario_id: str, seconds: range, seed: int = 7) -> list[list[tuple[str, float | None]]]:
    publisher = _publisher()
    scenario = _raw_scenarios()[scenario_id]
    cadence = json.loads((SCENARIOS / "smart-city-cadence-c2.json").read_text())
    specs, legacy = publisher.load_specs(scenario)
    assert not legacy
    return [publisher.plan_second(_inventory(), cadence, specs, legacy, s, int(scenario["duration_seconds"]), seed=seed)
            for s in seconds]


def _by_interface(events) -> Counter:
    by_name = {item["metadata"]["name"]: item["spec"]["interface"] for item in _inventory()["items"]}
    return Counter(by_name[name] for name, _ in events)


def test_two_loaded_twins_each_publish_their_own_profile_as_their_own_instances() -> None:
    scenario = _raw_scenarios()["smart-city-1n-shared-budget"]
    seconds = range(0, 3300)
    schedule = _schedule("smart-city-1n-shared-budget", seconds)
    counts = [_by_interface(events) for events in schedule]
    # Parking spot: 5.9/s for 300 s, then 29.4/s; device: base until 330 s.
    assert sum(c[PARKING] for c in counts[:300]) == round(5.9 * 300)
    assert sum(c[PARKING] for c in counts[300:1800]) == pytest.approx(29.4 * 1500, abs=1)
    # Device at its measured mu1 = 15.4/s (07/11/2026): base 6.2/s, peak 30.8/s.
    assert sum(c[DEVICE] for c in counts[:330]) == round(6.2 * 330)
    assert sum(c[DEVICE] for c in counts[330:1830]) == pytest.approx(30.8 * 1500, abs=1)
    assert sum(c[DEVICE] for c in counts[1830:]) == pytest.approx(6.2 * 1470, abs=1)
    # The device's cadence is not published on top of its load; streetlights keep theirs.
    assert sum(c["ngsi-ld-city-streetlight"] for c in counts[:60]) == 10 * 6
    total_published = sum(sum(c.values()) for c in counts)
    assert total_published > 0
    # Every loaded event carries its own interface's work; nothing else does.
    work = {entry["interface"]: entry["work_ms"] for entry in scenario["generator"]["queue"]["load_interfaces"]}
    by_name = {item["metadata"]["name"]: item["spec"]["interface"] for item in _inventory()["items"]}
    for events in schedule[:400]:
        for name, work_ms in events:
            assert work_ms == work.get(by_name[name])


def test_loaded_interfaces_are_interleaved_within_a_second() -> None:
    (events,) = _schedule("smart-city-1n-shared-budget", range(500, 501))
    by_name = {item["metadata"]["name"]: item["spec"]["interface"] for item in _inventory()["items"]}
    order = [by_name[name] for name, _ in events]
    first_half = Counter(order[: len(order) // 2])
    assert first_half[PARKING] > 5 and first_half[DEVICE] > 5


def test_the_device_pilot_loads_the_device_and_leaves_the_parking_spot_on_its_cadence() -> None:
    schedule = _schedule("smart-city-1n-device-capacity-pilot", range(0, 600))
    counts = [_by_interface(events) for events in schedule]
    assert sum(c[DEVICE] for c in counts[:120]) == round(7.5 * 120)
    assert sum(c[DEVICE] for c in counts[480:600]) == 90 * 120
    assert sum(c[PARKING] for c in counts) == 600 // 30  # one per 30 s nominal period


def test_a_multi_interface_profile_must_be_load_only() -> None:
    publisher = _publisher()
    scenario = json.loads(json.dumps(_raw_scenarios()["smart-city-1n-shared-budget"]))
    del scenario["arrival_rate_profile"]["rate_is_load_only"]
    with pytest.raises(ValueError, match="rate_is_load_only"):
        publisher.load_specs(scenario)


def test_matrix_helpers_name_the_loaded_interfaces() -> None:
    scenarios = load_scenarios(MATRIX / "scenarios.json")
    assert loaded_interfaces(scenarios["smart-city-1n-shared-budget"].generator) == [PARKING, DEVICE]
    assert primary_loaded_interface(scenarios["smart-city-1n-device-capacity-pilot"].generator) == DEVICE
    assert loaded_interfaces(scenarios["smart-city-1n-sustained-overload"].generator) == [PARKING]
    assert loaded_interfaces({}) == [PARKING]


def test_the_matrix_rejects_a_malformed_load_interfaces_entry(tmp_path) -> None:
    raw = json.loads((MATRIX / "scenarios.json").read_text())
    entry = next(s for s in raw["scenarios"] if s["id"] == "smart-city-1n-shared-budget")
    entry["generator"]["queue"]["load_interfaces"][1]["arrival_rate_profile"].pop("rate_is_load_only")
    path = tmp_path / "scenarios.json"
    path.write_text(json.dumps(raw))
    with pytest.raises(MatrixError, match="rate_is_load_only"):
        load_scenarios(path)
    entry["generator"]["queue"]["load_interfaces"][1]["arrival_rate_profile"]["rate_is_load_only"] = True
    entry["cpu_budget"] = "three cores"
    path.write_text(json.dumps(raw))
    with pytest.raises(MatrixError, match="cpu_budget"):
        load_scenarios(path)


# --------------------------------------------------------------------------- #
# The scenarios and the budget rule
# --------------------------------------------------------------------------- #


def test_the_device_pilot_is_the_parking_spot_pilot_step_for_step() -> None:
    raw = _raw_scenarios()
    parking, device = raw["smart-city-1n-capacity-pilot"], raw["smart-city-1n-device-capacity-pilot"]
    assert device["arrival_rate_profile"] == parking["arrival_rate_profile"]
    assert device["duration_seconds"] == parking["duration_seconds"]
    assert device["contingent"] is True and device["serves"] == {"rqs": [], "hypotheses": []}
    assert device["generator"]["queue"]["load_interfaces"] == [{"interface": DEVICE, "work_ms": 15.0}]
    assert "cpu_budget" not in device  # calibration runs on fixed-replica arms, no budget


def test_the_shared_budget_profile_follows_adr_0040_decision_3() -> None:
    scenario = _raw_scenarios()["smart-city-1n-shared-budget"]
    parking_steps = scenario["arrival_rate_profile"]["steps"]
    device = scenario["generator"]["queue"]["load_interfaces"][1]
    device_steps = device["arrival_rate_profile"]["steps"]
    assert [s["seconds"] for s in parking_steps] == [300, 1500, 1500]
    assert [s["seconds"] for s in device_steps] == [330, 1500, 1470]  # 30 s behind the parking spot
    assert sum(s["seconds"] for s in device_steps) == scenario["duration_seconds"] == 3300
    for entry, steps in ((scenario["generator"]["queue"]["load_interfaces"][0], parking_steps), (device, device_steps)):
        capacity = entry["capacity_hz"]
        assert steps[1]["rate_hz"] == pytest.approx(2 * capacity)  # twice its own one-replica capacity
        assert steps[0]["rate_hz"] == steps[2]["rate_hz"] == pytest.approx(0.4 * capacity, abs=0.05)
        assert entry["work_ms"] == 15.0


def test_the_budget_rule_with_the_placeholder_numbers() -> None:
    assert budget.replicas_for(29.4, 14.7) == 3  # 29.4 / (14.7 x 0.7) = 2.86
    assert budget.replicas_for(10.29, 14.7) == 1  # exactly one replica at rho*: no float-noise extra
    assert budget.replicas_for(0.0, 14.7) == 1
    loaded = [budget.LoadedTwin(PARKING, 29.4, 14.7), budget.LoadedTwin(DEVICE, 29.4, 14.7)]
    # 3 + 3 loaded, 4 unloaded, 1 spare = 11 pods at 275m
    assert budget.cpu_budget(loaded) == "3025m"
    assert budget.budget_millicores(loaded, pod_request_cores=budget.MICROSERVICE_POD_REQUEST_CORES) == 2750
    assert budget.budget_millicores(loaded, spare_pods=0) == 2750  # ADR-0040 Decision 7's escalation
    with pytest.raises(ValueError):
        budget.replicas_for(29.4, 0.0)


def test_the_scenario_budget_is_the_rule_applied_to_its_own_fields() -> None:
    scenario = _raw_scenarios()["smart-city-1n-shared-budget"]
    assert scenario["cpu_budget"] == budget.scenario_cpu_budget(scenario["arrival_rate_profile"], scenario["generator"])
    assert scenario["cpu_budget"] == "3025m"


def test_peak_rates() -> None:
    assert budget.peak_rate_hz({"type": "staircase", "steps": [{"rate_hz": 5.9, "seconds": 1}, {"rate_hz": 29.4, "seconds": 1}]}) == 29.4
    assert budget.peak_rate_hz({"type": "ramp", "start_rate_hz": 5, "end_rate_hz": 40}) == 40
    with pytest.raises(ValueError):
        budget.peak_rate_hz({"type": "trace_replay"})


# --------------------------------------------------------------------------- #
# Placeholders block a plan
# --------------------------------------------------------------------------- #


def test_no_registered_scenario_carries_a_placeholder() -> None:
    # The device capacity placeholder was replaced by the calibration pilot's
    # measurement on 07/11/2026.
    scenarios = load_scenarios(MATRIX / "scenarios.json")
    assert {s.id: s.placeholders for s in scenarios.values() if s.placeholders} == {}


def test_a_run_matrix_cannot_name_a_scenario_with_placeholders(tmp_path) -> None:
    matrix = {
        "version": 1,
        "repetition_policy": {"minimum_per_cell": 1, "adaptive": False, "convergence_targets": {},
                              "maximum_per_cell": 1},
        "interleaving": {"pattern": "ABBA"},
        "cells": [{"id": "c4-vanilla", "system": "ktwin-vanilla", "scenario": "smart-city-1n-shared-budget"}],
    }
    path = tmp_path / "run-matrix.json"
    path.write_text(json.dumps(matrix))
    # The real scenario no longer has a placeholder, so the guard is checked
    # on a copy that still declares one.
    raw = json.loads((MATRIX / "scenarios.json").read_text())
    entries = raw.get("scenarios", raw)
    for entry in (entries if isinstance(entries, list) else entries.values()):
        if entry.get("id") == "smart-city-1n-shared-budget":
            entry["placeholders"] = ["device capacity"]
    with_placeholder = tmp_path / "scenarios.json"
    with_placeholder.write_text(json.dumps(raw))
    with pytest.raises(MatrixError, match="placeholder"):
        load_bundle(systems_path=MATRIX / "systems.json", scenarios_path=with_placeholder,
                    run_matrix_path=path)
    # The real file, measured, builds.
    load_bundle(systems_path=MATRIX / "systems.json", scenarios_path=MATRIX / "scenarios.json", run_matrix_path=path)
    # The same matrix on the negative control (no placeholders) builds.
    matrix["cells"][0]["scenario"] = "smart-city-1n-sustained-overload"
    path.write_text(json.dumps(matrix))
    load_bundle(systems_path=MATRIX / "systems.json", scenarios_path=MATRIX / "scenarios.json", run_matrix_path=path)


# --------------------------------------------------------------------------- #
# The harness applies the budget with the arm, and records it
# --------------------------------------------------------------------------- #


class _Recorder:
    def __init__(self):
        self.calls = []

    def run(self, argv, **kwargs):
        self.calls.append(list(argv))
        return CompletedCommand(0, "", "", 0.0)


def _system() -> SystemDef:
    return SystemDef(id="ktwin-vanilla", label="KTWIN vanilla", role="baseline", contingent=False, selects={})


def test_a_budget_reaches_apply_sh_and_no_budget_passes_nothing() -> None:
    recorder = _Recorder()
    run_module._apply_system_arm(_system(), recorder, cpu_budget="3025m")
    run_module._apply_system_arm(_system(), recorder)
    with_budget, without = recorder.calls
    assert with_budget[0] == "bash" and with_budget[1].endswith("src/manifests/overlays/apply.sh")
    assert with_budget[2:] == ["ktwin-vanilla", "--cpu-budget", "3025m"]
    assert without[2:] == ["ktwin-vanilla"]
    recorder = _Recorder()
    run_module._drain_then_apply_arm(_system(), recorder, "ktwin", timeout_seconds=60, cpu_budget="3025m")
    assert recorder.calls[-1][-2:] == ["--cpu-budget", "3025m"]


def test_the_record_carries_the_budget() -> None:
    scenarios = load_scenarios(MATRIX / "scenarios.json")
    planned = PlannedRun(run_id="run-0001", cell_id="c", system="ktwin-vanilla",
                         scenario="smart-city-1n-shared-budget", repetition_index=0, seed=42,
                         block_index=0, position_in_block=0)
    outcome = run_module.run_one(planned, system=_system(), scenario=scenarios["smart-city-1n-shared-budget"],
                                 runner=DryRunRunner(), dry_run=True)
    assert outcome.record["fidelity"]["cpu_budget"] == "3025m"
    control = replace(planned, scenario="smart-city-1n-sustained-overload")
    outcome = run_module.run_one(control, system=_system(), scenario=scenarios["smart-city-1n-sustained-overload"],
                                 runner=DryRunRunner(), dry_run=True)
    assert outcome.record["fidelity"]["cpu_budget"] is None


# --------------------------------------------------------------------------- #
# The pilot reads every loaded interface
# --------------------------------------------------------------------------- #


def test_the_pilot_takes_its_loaded_interfaces_from_the_scenario() -> None:
    scenarios = load_scenarios(MATRIX / "scenarios.json")
    assert [i for i, _ in pilot.loaded_profiles(scenarios["smart-city-1n-capacity-pilot"])] == [PARKING]
    device = pilot.loaded_profiles(scenarios["smart-city-1n-device-capacity-pilot"])
    assert device == [(DEVICE, scenarios["smart-city-1n-device-capacity-pilot"].arrival_rate_profile)]
    shared = pilot.loaded_profiles(scenarios["smart-city-1n-shared-budget"])
    assert [i for i, _ in shared] == [PARKING, DEVICE]
    assert shared[1][1]["steps"][0]["seconds"] == 330


def test_rehearsal_series_keep_their_names_for_one_interface_and_split_for_two() -> None:
    assert pilot.rehearsal_queries() == pilot.REHEARSAL_QUERIES
    assert "completion_rate_hz" in pilot.REHEARSAL_QUERIES
    assert f'twin_interface="{PARKING}"' in pilot.REHEARSAL_QUERIES["completion_rate_hz"]
    two = pilot.rehearsal_queries([PARKING, DEVICE])
    assert f'twin_interface="{DEVICE}"' in two[f"completion_rate_hz@{DEVICE}"]
    assert "completion_rate_hz" not in two and two["eac_actions_total"] == pilot.REHEARSAL_QUERIES["eac_actions_total"]


def test_knee_fields_keep_the_old_shape_for_one_interface() -> None:
    steps = [{"offered_rate_hz": 15, "completion_rate_hz": 10.0, "loaded_queue_ready_end": 0}]
    assert pilot.knee_fields({DEVICE: steps}) == {"steps": steps, "knee_offered_rate_hz": 15}
    two = pilot.knee_fields({PARKING: [], DEVICE: steps})
    assert two["knee_by_interface"] == {PARKING: None, DEVICE: 15} and two["knee_offered_rate_hz"] is None


def test_summarise_step_reads_the_named_interface() -> None:
    class Http:
        def __init__(self):
            self.queries = []

        def get_json(self, path, params=None):
            self.queries.append(params["query"])
            return {"data": {"resultType": "matrix", "result": []}}

    http = Http()
    pilot.summarise_step(http, 15.0, 0.0, 120.0, DEVICE)
    assert any(f'twin_interface="{DEVICE}"' in q for q in http.queries)
    assert not any(PARKING in q for q in http.queries)


def test_ceil_rule_matches_math() -> None:
    for peak, cap in ((29.4, 14.7), (5.9, 14.7), (60.0, 14.7)):
        assert budget.replicas_for(peak, cap) == max(1, math.ceil(peak / (cap * 0.7) - 1e-9))


# --------------------------------------------------------------------------- #
# Arm switches wait for the previous form to be drained (07/11/2026)
# --------------------------------------------------------------------------- #


def test_leftover_forms_names_the_other_form_only() -> None:
    from harness.run import _leftover_forms

    names = {"deployment/ngsi-ld-city-device", "scaledobject/ngsi-ld-city-device-scaledobject",
             "deployment/ngsi-ld-city-device-00001-deployment", "service/ngsi-ld-city-parkingspot",
             "deployment/ngsi-ld-city-parkingspot"}
    modes = {"ngsi-ld-city-device": "serverless", "ngsi-ld-city-parkingspot": "microservice"}
    assert _leftover_forms(modes, names) == [
        "deployment/ngsi-ld-city-device", "scaledobject/ngsi-ld-city-device-scaledobject",
        "ksvc/ngsi-ld-city-parkingspot"]
    assert _leftover_forms({"ngsi-ld-city-device": "serverless"}, {"deployment/ngsi-ld-city-device-00001-deployment"}) == []


# --------------------------------------------------------------------------- #
# Every plan v5 metric reaches the written record (deviation 6, 07/11/2026)
# --------------------------------------------------------------------------- #


def test_every_plan_v5_metric_is_written_for_every_campaign4_cell() -> None:
    """Campaign 4's first launch wrote no ``*_weakest_loaded`` metric: the
    harness collected it, then the record writer dropped it because its name
    depends on the scenario and sat on no fixed list. The stress gate and
    both H4 criteria read it. This checks the WRITTEN record, per cell."""
    bundle = load_bundle(systems_path=MATRIX / "systems.json", scenarios_path=MATRIX / "scenarios.json",
                         run_matrix_path=MATRIX / "run-matrix-campaign4.json")
    plan = json.loads((MATRIX / "pre-registration-v5.json").read_text())
    eac_metrics = {"eac_switches_to_microservice", "eac_switches_to_serverless", "eac_actions",
                   "eac_microservice_seconds", "eac_actions_raw_edges"}
    for cell in bundle.run_matrix.cells:
        planned = PlannedRun(run_id="run-0001", cell_id=cell.id, system=cell.system, scenario=cell.scenario,
                             repetition_index=0, seed=42, block_index=0, position_in_block=0)
        outcome = run_module.run_one(planned, system=bundle.systems[cell.system],
                                     scenario=bundle.scenarios[cell.scenario], runner=DryRunRunner(), dry_run=True)
        metrics = outcome.record["metrics"]
        for criterion in plan["criteria"]:
            if cell.scenario not in criterion["scenarios"]:
                continue
            if cell.system not in (criterion["treatment"], criterion.get("reference")):
                continue
            if criterion["metric"] in eac_metrics and not cell.system.startswith("ours-"):
                continue
            assert criterion["metric"] in metrics, f"{cell.id} lacks {criterion['metric']} ({criterion['id']})"


def test_secondary_loaded_names_cover_the_two_interface_scenario() -> None:
    scenarios = load_scenarios(MATRIX / "scenarios.json")
    names = run_module.campaign4.secondary_loaded_metric_names(scenarios["smart-city-1n-shared-budget"].generator)
    assert "within_td_share_loaded_stress_weakest_loaded" in names
    assert "odte_ge_target_fraction_loaded_stress_weakest_loaded" in names
    assert "within_td_share_loaded_stress__device" in names
    assert not any(n.endswith("__parkingspot") for n in names)
    single = run_module.campaign4.secondary_loaded_metric_names(scenarios["smart-city-1n-sustained-overload"].generator)
    assert set(single) == {f"{m}_weakest_loaded" for m in run_module.campaign4.WEAKEST_LOADED_METRICS}
