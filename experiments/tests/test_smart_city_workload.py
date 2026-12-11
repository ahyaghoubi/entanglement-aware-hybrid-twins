"""Workload contracts that would otherwise make ODTE measure the wrong devices."""
from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path

from harness import inject
from odte_collector.config import CAMPAIGN4_LATENCY_EDGES
from harness.matrix import load_bundle
from harness.run import _verify_workload_inventory, build_load_plan
from harness.runner import CompletedCommand
import pytest

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / 'experiments/scenarios'


def _publisher():
    path = ROOT / 'experiments/configs/mqtt-replay/smart_city.py'
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location('smart_city_test_module', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_inventory_relationships_are_closed_and_neighbourhoods_are_isolated():
    spec = importlib.util.spec_from_file_location('inventory_test_module', SCENARIOS / 'smart_city_inventory.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for n in (1, 5):
        inventory = json.loads((SCENARIOS / f'smart-city-{n}n-instances.json').read_text())
        assert inventory == module.build(n)
        assert len(inventory['items']) == 24 * n
        by_name = {item['metadata']['name']: item for item in inventory['items']}
        for item in inventory['items']:
            source_nb = item['metadata']['name'].split('-nb')[-1] if '-nb' in item['metadata']['name'] else '001'
            for link in item['spec']['twinInstanceRelationships']:
                target = by_name[link['instance']]
                target_nb = link['instance'].split('-nb')[-1] if '-nb' in link['instance'] else '001'
                assert source_nb == target_nb
                assert target['spec']['interface'] == link['interface']


def test_nominal_schedule_and_dropout_match_measurement_targets():
    publisher = _publisher()
    inventory = json.loads((SCENARIOS / 'smart-city-1n-instances.json').read_text())
    cadence = json.loads((SCENARIOS / 'smart-city-cadence.json').read_text())
    profile = {'type': 'ramp', 'start_rate_hz': 5.0, 'end_rate_hz': 40.0}
    normal = [publisher.identities_for_second(inventory, cadence, profile, s, 900) for s in range(60)]
    measured = set(cadence['interfaces'])
    by_name = {item['metadata']['name']: item['spec']['interface'] for item in inventory['items']}
    counts = Counter(by_name[name] for second in normal for name in second)
    assert set(counts) == measured
    assert counts['ngsi-ld-city-streetlight'] == 10
    assert counts['ngsi-ld-city-device'] == 1
    dropped = [publisher.identities_for_second(
        inventory, cadence, profile, s, 900, dropout_start=0, dropout_seconds=60,
        dropout_fraction=0.2,
    ) for s in range(60)]
    dropped_names = {name for second in dropped for name in second if by_name[name] == 'ngsi-ld-city-streetlight'}
    assert len(dropped_names) == 8
    assert sum(map(len, normal)) - sum(map(len, dropped)) == 2


def test_harness_uses_inventory_publisher_and_real_blackout_schedule():
    bundle = load_bundle(
        systems_path=ROOT / 'experiments/matrix/systems.json',
        scenarios_path=ROOT / 'experiments/matrix/scenarios.json',
        run_matrix_path=ROOT / 'experiments/matrix/run-matrix.json',
        scenarios_dir=SCENARIOS,
        injectors_path=SCENARIOS / 'degradation-injectors.json',
    )
    scenario = bundle.scenarios['smart-city-1n-device-dropout']
    plan = build_load_plan(scenario, injection=inject.build_injection_plan(scenario, bundle.injectors))
    command = plan.primary[0]
    assert command[:3] == ('python3', 'experiments/configs/mqtt-replay/smart_city.py', scenario.id)
    assert command[command.index('--blackout-start') + 1] == '300'
    assert command[command.index('--blackout-seconds') + 1] == '300'
    assert command[command.index('--drop-fraction') + 1] == '0.2'


def test_arrival_seed_reaches_both_generators_and_varies_mqtt_phase():
    bundle = load_bundle(
        systems_path=ROOT / 'experiments/matrix/systems.json',
        scenarios_path=ROOT / 'experiments/matrix/scenarios.json',
        run_matrix_path=ROOT / 'experiments/matrix/run-matrix.json',
        scenarios_dir=SCENARIOS,
        injectors_path=SCENARIOS / 'degradation-injectors.json',
    )
    plan = build_load_plan(bundle.scenarios['smart-city-1n-burst'], arrival_seed=42)
    assert 'ARRIVAL_OFFSET_MS=42' in plan.primary[0]
    assert plan.primary[1][-2:] == ('--seed', '42')
    publisher = _publisher()
    assert publisher.arrival_phase(42) != publisher.arrival_phase(43)


def test_cadence_targets_match_collector_eac_and_recording_rules():
    # The deployed overlays follow campaign 2's cadence since 05/10/2026
    # (ADR-0030); campaign 1's cadence file is kept unchanged for its records.
    cadence = json.loads((SCENARIOS / 'smart-city-cadence-c2.json').read_text())
    collector = json.loads((ROOT / 'src/manifests/overlays/ours-rule/collector-config.json').read_text())
    eac = json.loads((ROOT / 'src/manifests/overlays/ours-rule/eac-config.json').read_text())
    inventory = json.loads((SCENARIOS / 'smart-city-1n-instances.json').read_text())
    assert set(collector['interfaces']) == set(cadence['interfaces']) == set(eac['interfaces'])
    assert collector['instance_interface_map'] == {
        item['metadata']['name']: item['spec']['interface'] for item in inventory['items']
        if item['spec']['interface'] in cadence['interfaces']
    }
    for interface, spec in cadence['interfaces'].items():
        period = spec['nominal_period_seconds']
        # T_d is chosen from the campaign 2 ladder; campaign 4's finer latency
        # edges (item 30) are resolution, never a T_d.
        ladder = [b for b in collector['histogram_buckets'] if b not in CAMPAIGN4_LATENCY_EDGES]
        td = max(bucket for bucket in ladder if bucket <= period / 10)
        assert collector['interfaces'][interface]['nominal_update_period'] == period
        assert collector['interfaces'][interface]['desired_timeliness_td'] == td
        assert eac['interfaces'][interface]['desired_timeliness_td'] == td


def test_real_campaign_rejects_a_graph_with_one_missing_relationship():
    inventory = json.loads((SCENARIOS / 'smart-city-1n-instances.json').read_text())

    class Runner:
        def run(self, argv, **_kwargs):
            assert argv == ['kubectl', 'get', 'twininstances.dtd.ktwin', '-n', 'ktwin', '-o', 'json']
            return CompletedCommand(0, json.dumps(inventory), '', 0.0)

    _verify_workload_inventory('smart-city-1n', Runner())
    inventory['items'][0]['spec']['twinInstanceRelationships'].pop()
    with pytest.raises(RuntimeError, match='inventory differs'):
        _verify_workload_inventory('smart-city-1n', Runner())


def test_mqtt_target_reaches_the_publisher_only_when_given():
    # ktwin-bringup/host-load-endpoints.yaml exposes RabbitMQ on a NodePort so
    # the load path need not go through kubectl port-forward (26/09/2026).
    bundle = load_bundle(
        systems_path=ROOT / 'experiments/matrix/systems.json',
        scenarios_path=ROOT / 'experiments/matrix/scenarios.json',
        run_matrix_path=ROOT / 'experiments/matrix/run-matrix.json',
        scenarios_dir=SCENARIOS,
        injectors_path=SCENARIOS / 'degradation-injectors.json',
    )
    scenario = bundle.scenarios['smart-city-1n-steady-ramp']
    default = build_load_plan(scenario).primary[-1]
    assert '--host' not in default and '--port' not in default
    targeted = build_load_plan(scenario, mqtt_target='172.18.0.2:31883').primary[-1]
    assert targeted[targeted.index('--host') + 1] == '172.18.0.2'
    assert targeted[targeted.index('--port') + 1] == '31883'
    with pytest.raises(ValueError):
        build_load_plan(scenario, mqtt_target='no-port')


def test_endpoint_check_uses_the_mqtt_target(monkeypatch):
    from harness import run as run_module

    bundle = load_bundle(
        systems_path=ROOT / 'experiments/matrix/systems.json',
        scenarios_path=ROOT / 'experiments/matrix/scenarios.json',
        run_matrix_path=ROOT / 'experiments/matrix/run-matrix.json',
        scenarios_dir=SCENARIOS,
        injectors_path=SCENARIOS / 'degradation-injectors.json',
    )
    dialled = []

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(run_module.socket, 'create_connection', lambda addr, timeout: dialled.append(addr) or _Conn())
    run_module._verify_load_endpoints(
        [bundle.scenarios['smart-city-1n-device-dropout']], 'http://172.18.0.2:31080/', '172.18.0.2:31883'
    )
    assert dialled == [('172.18.0.2', 31883)]


def test_a_lead_in_holds_the_starting_rate_and_keeps_every_cadence():
    """The harness's ODTE lead-in (04/10/2026): one collector window at the
    scenario's starting rate, no burst, and a length every device period
    divides, so the measured run starts with a full ODTE window."""
    publisher = _publisher()
    cadence = json.loads((SCENARIOS / 'smart-city-cadence.json').read_text())
    burst = {'type': 'burst', 'baseline_rate_hz': 5.0, 'burst_rate_hz': 40.0,
             'burst_duration_seconds': 30, 'burst_count': 4}
    held = publisher.lead_in_profile(burst, 900, cadence, 300)
    assert all(publisher.rate_at_second(held, s, 300) == 5.0 for s in range(300))
    ramp = publisher.lead_in_profile({'type': 'ramp', 'start_rate_hz': 5.0, 'end_rate_hz': 40.0}, 900, cadence, 300)
    assert ramp['start_rate_hz'] == ramp['end_rate_hz'] < 5.1
    for bad in (0, 299, 90):
        try:
            publisher.lead_in_profile(burst, 900, cadence, bad)
        except ValueError:
            continue
        raise AssertionError(f'--lead-in {bad} should be refused')


def test_campaign_two_profiles_and_load_only_rates():
    publisher = _publisher()
    stair = {'type': 'staircase', 'steps': [{'rate_hz': 5, 'seconds': 2}, {'rate_hz': 20, 'seconds': 2}]}
    assert [publisher.rate_at_second(stair, s, 6) for s in range(6)] == [5, 5, 20, 20, 20, 20]
    ramp = {'type': 'burst_ramp', 'base_rate_hz': 6, 'ramp_seconds': 10, 'ramp_to_hz': 30, 'hold_seconds': 5,
            'hold_rate_hz': 60, 'cycles': 2, 'first_onset_seconds': 100, 'spacing_seconds': 50}
    assert publisher.rate_at_second(ramp, 99, 300) == 6
    assert 6 < publisher.rate_at_second(ramp, 105, 300) < 30
    assert publisher.rate_at_second(ramp, 112, 300) == 60
    assert publisher.rate_at_second(ramp, 115, 300) == 6
    assert publisher.rate_at_second(ramp, 162, 300) == 60  # second cycle
    duty = {'type': 'duty_cycle', 'active_rate_hz': 6, 'idle_rate_hz': 0, 'active_seconds': 60,
            'idle_seconds': 600, 'first_onset_seconds': 120}
    rates = [publisher.rate_at_second(duty, s, 3600) for s in range(3600)]
    assert rates[119] == 0 and rates[120] == 6 and rates[180] == 0 and rates[780] == 6
    assert 0.08 < sum(1 for r in rates if r > 0) / len(rates) <= 0.1

    inventory = json.loads((SCENARIOS / 'smart-city-1n-instances.json').read_text())
    cadence = json.loads((SCENARIOS / 'smart-city-cadence-c2.json').read_text())
    load_only = {'type': 'ramp', 'start_rate_hz': 0.0, 'end_rate_hz': 0.0, 'rate_is_load_only': True}
    idle = publisher.identities_for_second(inventory, cadence, load_only, 0, 60)
    by_name = {item['metadata']['name']: item['spec']['interface'] for item in inventory['items']}
    assert idle and all(by_name[n] != 'ngsi-ld-city-parkingspot' for n in idle)  # devices only, no load
    busy = {'type': 'ramp', 'start_rate_hz': 12.0, 'end_rate_hz': 12.0, 'rate_is_load_only': True}
    second = publisher.identities_for_second(inventory, cadence, busy, 0, 60)
    assert sum(1 for n in second if by_name[n] == 'ngsi-ld-city-parkingspot') == 12
    assert publisher.lead_in_profile(busy, 1800, cadence, 120)['rate_is_load_only'] is True


def test_work_scaling_multiplies_work_only_inside_its_window():
    publisher = _publisher()
    assert publisher.work_ms_at(50.0, 299, start=300, seconds=240, factor=2.0) == 50.0
    assert publisher.work_ms_at(50.0, 300, start=300, seconds=240, factor=2.0) == 100.0
    assert publisher.work_ms_at(50.0, 540, start=300, seconds=240, factor=2.0) == 50.0
    assert publisher.work_ms_at(None, 300, start=300, seconds=240, factor=2.0) is None


def test_harness_intended_rate_matches_the_publishers_own_schedule_for_every_scenario():
    """live.intended_rate_hz duplicates the publisher's rate_at_second for the
    campaign 2 profiles; pinned here against every real scenario. Until
    24/10/2026 the harness did not know burst_ramp or duty_cycle at all, so
    every run of those scenarios was invalid on "not measured"."""
    from harness import live

    publisher = _publisher()
    scenarios = json.loads((ROOT / 'experiments/matrix/scenarios.json').read_text())['scenarios']
    checked = 0
    for scenario in scenarios:
        profile, duration = scenario['arrival_rate_profile'], int(scenario['duration_seconds'])
        if not profile or not profile.get('rate_is_load_only'):
            continue
        intended = live.intended_rate_hz(profile, duration_seconds=duration)
        assert intended.available, (scenario['id'], intended.detail)
        scheduled = round(sum(publisher.rate_at_second(profile, s, duration) for s in range(duration)))
        assert intended.value * duration == pytest.approx(scheduled, abs=0.5), scenario['id']
        checked += 1
    assert checked >= 5  # pilot, capacity burst, work degradation, low duty, dropout control
