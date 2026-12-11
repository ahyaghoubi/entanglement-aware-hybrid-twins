"""Cross-package integration tests for the experiment harness.

Most importantly: a full --dry-run campaign over a small matrix must
produce run records that ``analysis.io.load_run_records`` -- the REAL
loader, owned by the analysis package, not a stand-in -- accepts without
modification. That is the contract the harness exists to honour (docs/
evaluation.md's run-record schema, as read from experiments/analysis/io.py).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from ktwin_common.httpclient import FakeTransport, HttpClient

from analysis.changepoint import detect_steady_state
from analysis.io import load_run_records

from harness import collect, energy, inject
from harness.fidelity import evaluate_fidelity
from harness.matrix import (
    Cell, InjectorDef, InterleavingPolicy, MatrixBundle, PlannedRun, RepetitionPolicy, RunMatrix,
    ScenarioDef, SystemDef, WorkloadDef,
)
from harness.run import (
    DEFAULT_WINDOW_SECONDS, _discard_first_window, _run_concurrently,
    _verify_mqtt_ingress, _wait_system_arm,
    build_load_plan, run_campaign, run_one,
)
from harness.runner import CompletedCommand, DryRunRunner, ScriptedResponse


def test_mqtt_ingress_preflight_rejects_disconnected_dispatcher() -> None:
    command = "rabbitmqctl list_queues"
    healthy = DryRunRunner(scripts={command: ScriptedResponse(
        stdout="mqtt-dispatcher-queue\t0\t0\t1\n",
    )})
    _verify_mqtt_ingress(healthy, "ktwin")
    assert healthy.calls[0]["argv"][:3] == ["kubectl", "-n", "ktwin"]

    disconnected = DryRunRunner(scripts={command: ScriptedResponse(
        stdout="mqtt-dispatcher-queue\t8700\t0\t0\n",
    )})
    with pytest.raises(RuntimeError, match="ready=8700.*consumers=0"):
        _verify_mqtt_ingress(disconnected, "ktwin")

# --------------------------------------------------------------------------- #
# A small, self-contained matrix fixture (no JSON files needed for these tests)
# --------------------------------------------------------------------------- #


def _system(system_id: str, *, role: str = "baseline", contingent: bool = False) -> SystemDef:
    return SystemDef(id=system_id, label=system_id, role=role, contingent=contingent, selects={})


def _scenario(
    scenario_id: str,
    *,
    duration_seconds: float = 900.0,
    arrival_rate_profile: dict | None = None,
    contingent: bool = False,
) -> ScenarioDef:
    return ScenarioDef(
        id=scenario_id,
        kind="load_shape",
        label=scenario_id,
        workload="test-workload",
        contingent=contingent,
        duration_seconds=duration_seconds,
        arrival_rate_profile=arrival_rate_profile
        or {"type": "ramp", "start_rate_hz": 10.0, "end_rate_hz": 30.0, "shape": "linear"},
        degradation_injector=None,
        seed_policy={"shared_within_ab_pair": True, "vary_across_blocks": True},
        serves={"rqs": ["RQ2"], "hypotheses": ["H1"]},
        generator={"http": {"tool": "k6", "config": "ramp.js"}, "queue": None},
    )


def _small_bundle(*, minimum_per_cell: int = 4) -> MatrixBundle:
    systems = {"system-a": _system("system-a"), "system-b": _system("system-b", role="sut")}
    scenarios = {"scenario-a": _scenario("scenario-a")}
    cells = (
        Cell(id="scenario-a__system-a", system="system-a", scenario="scenario-a"),
        Cell(id="scenario-a__system-b", system="system-b", scenario="scenario-a"),
    )
    run_matrix = RunMatrix(
        version=1,
        repetition_policy=RepetitionPolicy(
            minimum_per_cell=minimum_per_cell, adaptive=True, convergence_targets={"median": 0.1}, maximum_per_cell=40
        ),
        interleaving=InterleavingPolicy(pattern="ABBA", description="test"),
        cells=cells,
    )
    return MatrixBundle(systems=systems, scenarios=scenarios, run_matrix=run_matrix)


# --------------------------------------------------------------------------- #
# Full dry-run campaign -> the REAL analysis.io loader accepts every record
# --------------------------------------------------------------------------- #


def test_full_dry_run_campaign_produces_records_the_real_loader_accepts(tmp_path: Path) -> None:
    bundle = _small_bundle(minimum_per_cell=4)
    out_dir = tmp_path / "runs"
    result = run_campaign(bundle, seed=42, out_dir=out_dir, dry_run=True)

    assert len(result.completed_run_ids) == len(result.planned_run_ids) == 2 * 4  # 2 systems x 1 ABBA block x 4 reps...
    # (minimum_per_cell=4 -> 2 blocks of 4 runs each system appears twice per block -> 4 per system)

    records = load_run_records(out_dir)
    assert len(records) == len(result.completed_run_ids)
    run_ids = {r.run_id for r in records}
    assert run_ids == set(result.completed_run_ids)

    for record in records:
        assert record.fidelity.get("synthetic") is True
        assert record.fidelity["valid"] is True
        assert record.git_sha == "0000000synthetic"
        assert record.metric_values("throughput") is not None


def test_campaign_manifest_is_written_outside_the_flat_glob(tmp_path: Path) -> None:
    """The campaign manifest must not itself be picked up by
    analysis.io.load_run_records's non-recursive *.json glob over out_dir --
    it lives under out_dir/_campaign/, one level down."""
    bundle = _small_bundle(minimum_per_cell=2)
    out_dir = tmp_path / "runs"
    result = run_campaign(bundle, seed=1, out_dir=out_dir, dry_run=True)

    assert result.manifest_path.exists()
    assert result.manifest_path.parent.name == "_campaign"
    top_level_json = list(out_dir.glob("*.json"))
    assert result.manifest_path not in top_level_json

    manifest = json.loads(result.manifest_path.read_text())
    assert set(manifest["completed_run_ids"]) == set(result.completed_run_ids)

    # And the loader must still work over the whole directory (manifest
    # tucked away in its subdirectory does not trip the schema check).
    records = load_run_records(out_dir)
    assert len(records) == len(result.completed_run_ids)


# --------------------------------------------------------------------------- #
# Resume support
# --------------------------------------------------------------------------- #


def test_resume_skips_completed_runs(tmp_path: Path) -> None:
    bundle = _small_bundle(minimum_per_cell=2)
    out_dir = tmp_path / "runs"

    first = run_campaign(bundle, seed=5, out_dir=out_dir, dry_run=True)
    assert len(first.completed_run_ids) == 4
    assert first.resumed_skipped_run_ids == ()

    second = run_campaign(bundle, seed=5, out_dir=out_dir, dry_run=True)
    assert second.completed_run_ids == ()
    assert set(second.resumed_skipped_run_ids) == set(first.completed_run_ids)

    third = run_campaign(bundle, seed=5, out_dir=out_dir, dry_run=True, resume=False)
    assert set(third.completed_run_ids) == set(first.completed_run_ids)
    assert third.resumed_skipped_run_ids == ()


def test_a_crash_mid_write_leaves_no_record_for_resume_to_trust(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression (26/09/2026): records were written with write_text, so a
    power cut mid-write left a truncated <run_id>.json that resume then
    skipped as complete."""
    import os as _os

    from harness import run as run_module

    bundle = _small_bundle(minimum_per_cell=2)
    out_dir = tmp_path / "runs"
    real_replace = _os.replace
    calls = {"n": 0}

    def crash_on_second_record(src, dst):
        if str(dst).endswith(".json") and "manifest" not in str(dst):
            calls["n"] += 1
            if calls["n"] == 2:
                raise KeyboardInterrupt("simulated power cut")
        return real_replace(src, dst)

    monkeypatch.setattr(run_module.os, "replace", crash_on_second_record)
    with pytest.raises(KeyboardInterrupt):
        run_campaign(bundle, seed=5, out_dir=out_dir, dry_run=True)
    monkeypatch.setattr(run_module.os, "replace", real_replace)

    # Exactly one complete record; the interrupted one does not exist as
    # *.json, and every *.json that does exist parses.
    records = sorted(out_dir.glob("*.json"))
    assert len(records) == 1
    for record in records:
        json.loads(record.read_text())

    resumed = run_campaign(bundle, seed=5, out_dir=out_dir, dry_run=True)
    assert len(resumed.resumed_skipped_run_ids) == 1
    assert len(resumed.completed_run_ids) == 3
    assert len(load_run_records(out_dir)) == 4


def test_real_campaign_applies_the_named_arm_before_collecting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The record must never name an arm that was only selected in JSON."""
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("dedicated test config")
    monkeypatch.setenv("KUBECONFIG", str(kubeconfig))
    calls: list[tuple[str, ...]] = []

    class Runner:
        def run(self, argv, **kwargs):
            calls.append(tuple(argv))
            if list(argv) == ["kubectl", "config", "current-context"]:
                return CompletedCommand(0, "test-context\n", "", 0.0)
            return CompletedCommand(0, "", "", 0.0)

    def fake_run_one(planned, **kwargs):
        assert calls[-1][-1] == planned.system
        assert calls[-1][0] == "bash"
        return SimpleNamespace(
            record={"run_id": planned.run_id},
            fidelity_report=SimpleNamespace(valid=True),
        )

    monkeypatch.setattr("harness.run.run_one", fake_run_one)
    result = run_campaign(
        _small_bundle(minimum_per_cell=1), seed=1, out_dir=tmp_path / "pilot",
        dry_run=False, runner=Runner(), only_cell="scenario-a__system-a",
        expected_context="test-context",
    )
    assert len(result.completed_run_ids) == 2  # one A/B/B/A block visits the arm twice
    assert len(calls) == 3  # context check, then reset the arm before each run


def test_real_campaign_stops_before_load_when_arm_application_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("dedicated test config")
    monkeypatch.setenv("KUBECONFIG", str(kubeconfig))

    class Runner:
        def run(self, argv, **kwargs):
            if list(argv) == ["kubectl", "config", "current-context"]:
                return CompletedCommand(0, "test-context\n", "", 0.0)
            return CompletedCommand(1, "", "overlay rejected", 0.0)

    def never_run(*args, **kwargs):
        pytest.fail("load ran after arm application failed")

    monkeypatch.setattr("harness.run.run_one", never_run)
    with pytest.raises(RuntimeError, match="overlay rejected"):
        run_campaign(
            _small_bundle(minimum_per_cell=1), seed=1, out_dir=tmp_path / "pilot",
            dry_run=False, runner=Runner(), only_cell="scenario-a__system-a",
            expected_context="test-context",
        )


def test_arm_waits_for_observed_mode_and_resource_readiness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    overlay = tmp_path / 'example'
    overlay.mkdir()
    (overlay / 'twin-interfaces.yaml').write_text('''\
metadata:
  name: airq
spec:
  executionMode: serverless
  scalingPolicy: queue-length
  service:
    autoScaling:
      minScale: null
      maxScale: 20
''')
    monkeypatch.setattr('harness.run.time.sleep', lambda _: None)
    calls = []

    class Runner:
        def run(self, argv, **kwargs):
            calls.append(argv)
            if argv[:3] == ['kubectl', 'get', 'twininterfaces']:
                ready = len([c for c in calls if c[:3] == ['kubectl', 'get', 'twininterfaces']]) > 1
                item = {'metadata': {'name': 'airq'},
                        'spec': {'executionMode': 'serverless', 'scalingPolicy': 'queue-length',
                                 'service': {'autoScaling': {'minScale': None, 'maxScale': 20}}},
                        'status': {'observedExecutionMode': 'serverless' if ready else 'microservice'}}
                return CompletedCommand(0, json.dumps({'items': [item]}), '', 0.0)
            return CompletedCommand(0, 'ready', '', 0.0)

    _wait_system_arm(SimpleNamespace(id='example'), Runner(), tmp_path)
    assert len([c for c in calls if c[:3] == ['kubectl', 'get', 'twininterfaces']]) == 2
    readiness = [c for c in calls if c[:2] in (['kubectl', 'wait'], ['kubectl', 'rollout'])]
    assert readiness[-1][:3] == ['kubectl', 'wait', 'ksvc/airq']
    # Then the previous form must be gone (07/11/2026, ADR-0040 budget).
    assert ['kubectl', 'get', 'deployments', '-n', 'ktwin', '-o', 'name'] in calls


def test_a_timed_out_cutover_is_retried_before_the_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Deviation 6 (07/11/2026): the operator gave up on a switch while the
    previous arm's pods held the shared budget, and never retried, because
    re-applying the same spec does not change the generation. The wait clears
    the marker (a status write) and the switch then completes."""
    overlay = tmp_path / 'all-microservice'
    overlay.mkdir()
    (overlay / 'twin-interfaces.yaml').write_text('''\
metadata:
  name: airq
spec:
  executionMode: microservice
  scalingPolicy: queue-length
  service:
    autoScaling:
      minScale: 1
      maxScale: 20
''')
    monkeypatch.setattr('harness.run.time.sleep', lambda _: None)
    calls = []
    cleared = []

    class Runner:
        def run(self, argv, **kwargs):
            calls.append(argv)
            if argv[:3] == ['kubectl', 'get', 'twininterfaces']:
                status = ({'observedExecutionMode': 'microservice'} if cleared else
                          {'observedExecutionMode': 'serverless', 'cutoverFailedMode': 'microservice',
                           'cutoverFailedGeneration': 654})
                item = {'metadata': {'name': 'airq'},
                        'spec': {'executionMode': 'microservice', 'scalingPolicy': 'queue-length',
                                 'service': {'autoScaling': {'minScale': 1, 'maxScale': 20}}},
                        'status': status}
                return CompletedCommand(0, json.dumps({'items': [item]}), '', 0.0)
            if argv[:3] == ['kubectl', 'patch', 'twininterface']:
                cleared.append(argv)
            return CompletedCommand(0, 'ready', '', 0.0)

    _wait_system_arm(SimpleNamespace(id='all-microservice'), Runner(), tmp_path)
    assert len(cleared) == 1
    patch = cleared[0]
    assert patch[3] == 'airq' and '--subresource=status' in patch
    assert json.loads(patch[patch.index('-p') + 1]) == {
        'status': {'cutoverFailedMode': None, 'cutoverFailedGeneration': None}}


def test_a_cutover_is_retried_at_most_a_bounded_number_of_times(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from harness import run as run_module
    overlay = tmp_path / 'all-microservice'
    overlay.mkdir()
    (overlay / 'twin-interfaces.yaml').write_text('''\
metadata:
  name: airq
spec:
  executionMode: microservice
  scalingPolicy: queue-length
  service:
    autoScaling:
      minScale: 1
      maxScale: 20
''')
    monkeypatch.setattr('harness.run.time.sleep', lambda _: None)
    monkeypatch.setattr(run_module, 'ARM_RECONCILE_SECONDS', 0.05)
    patches = []

    class Runner:
        def run(self, argv, **kwargs):
            if argv[:3] == ['kubectl', 'get', 'twininterfaces']:
                item = {'metadata': {'name': 'airq'},
                        'spec': {'executionMode': 'microservice', 'scalingPolicy': 'queue-length',
                                 'service': {'autoScaling': {'minScale': 1, 'maxScale': 20}}},
                        'status': {'observedExecutionMode': 'serverless', 'cutoverFailedMode': 'microservice'}}
                return CompletedCommand(0, json.dumps({'items': [item]}), '', 0.0)
            if argv[:3] == ['kubectl', 'patch', 'twininterface']:
                patches.append(argv)
            return CompletedCommand(0, '', '', 0.0)

    with pytest.raises(RuntimeError, match='did not reconcile'):
        _wait_system_arm(SimpleNamespace(id='all-microservice'), Runner(), tmp_path)
    assert len(patches) == run_module.CUTOVER_RETRIES_PER_ARM


def test_predictive_arm_accepts_a_reconciled_controller_mode(tmp_path: Path) -> None:
    overlay = tmp_path / 'ours-predictive'
    overlay.mkdir()
    (overlay / 'twin-interfaces.yaml').write_text('''\
metadata:
  name: airq
spec:
  executionMode: serverless
  scalingPolicy: queue-length
  service:
    autoScaling:
      minScale: null
      maxScale: 20
''')
    calls = []

    class Runner:
        def run(self, argv, **kwargs):
            calls.append(argv)
            if argv[:3] == ['kubectl', 'get', 'twininterfaces']:
                item = {'metadata': {'name': 'airq'},
                        'spec': {'executionMode': 'microservice', 'scalingPolicy': 'queue-length',
                                 'service': {'autoScaling': {'minScale': None, 'maxScale': 20}}},
                        'status': {'observedExecutionMode': 'microservice'}}
                return CompletedCommand(0, json.dumps({'items': [item]}), '', 0.0)
            return CompletedCommand(0, 'ready', '', 0.0)

    _wait_system_arm(SimpleNamespace(id='ours-predictive'), Runner(), tmp_path)
    readiness = [c for c in calls if c[:2] in (['kubectl', 'wait'], ['kubectl', 'rollout'])]
    assert readiness[-1][:3] == ['kubectl', 'rollout', 'status']
    assert 'deployment/airq' in readiness[-1]


def test_real_campaign_rejects_unready_workload_before_applying_arm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("dedicated test config")
    monkeypatch.setenv("KUBECONFIG", str(kubeconfig))
    base = _small_bundle(minimum_per_cell=1)
    bundle = MatrixBundle(
        systems=base.systems, scenarios=base.scenarios, run_matrix=base.run_matrix,
        workloads={"test-workload": WorkloadDef(
            id="test-workload", label="unready", neighbourhoods=1,
            twin_interfaces=(), campaign_ready=False,
        )},
    )

    class Runner:
        def run(self, argv, **kwargs):
            assert list(argv) == ["kubectl", "config", "current-context"]
            return CompletedCommand(0, "test-context\n", "", 0.0)

    with pytest.raises(RuntimeError, match="not campaign-ready"):
        run_campaign(
            bundle, seed=1, out_dir=tmp_path / "runs", dry_run=False,
            runner=Runner(), only_cell="scenario-a__system-a",
            expected_context="test-context",
        )


# --------------------------------------------------------------------------- #
# Fidelity invalidation, through run_one, with synthetic overrides
# --------------------------------------------------------------------------- #


def _one_planned_run(bundle: MatrixBundle):
    from harness.matrix import expand_plan

    plan = expand_plan(bundle, seed=1, minimum_override=1)
    return plan[0]


def test_run_one_marks_invalid_on_arrival_rate_mismatch() -> None:
    bundle = _small_bundle(minimum_per_cell=1)
    planned = _one_planned_run(bundle)
    system = bundle.systems[planned.system]
    scenario = bundle.scenarios[planned.scenario]
    outcome = run_one(
        planned, system=system, scenario=scenario, runner=DryRunRunner(), dry_run=True,
        synthetic_overrides={"achieved_rate_hz": 999.0},  # intended is ~20 Hz; wildly off
    )
    assert outcome.fidelity_report.valid is False
    assert any("arrival_rate" in reason for reason in outcome.fidelity_report.reasons)
    assert outcome.record["fidelity"]["valid"] is False


def test_run_one_marks_invalid_on_nonzero_dropped_iterations() -> None:
    bundle = _small_bundle(minimum_per_cell=1)
    planned = _one_planned_run(bundle)
    system = bundle.systems[planned.system]
    scenario = bundle.scenarios[planned.scenario]
    outcome = run_one(
        planned, system=system, scenario=scenario, runner=DryRunRunner(), dry_run=True,
        synthetic_overrides={"dropped_iterations": 7},
    )
    assert outcome.fidelity_report.valid is False
    assert any("dropped_iterations" in reason for reason in outcome.fidelity_report.reasons)
    assert outcome.record["metrics"]["dropped_iterations"] == 7


def test_run_one_marks_valid_by_default() -> None:
    """The unoverridden synthetic path is constructed to naturally reach
    steady state and pass every monitor -- otherwise every other dry-run
    test above (which does not touch fidelity) would be silently exercising
    a broken run, undetected."""
    bundle = _small_bundle(minimum_per_cell=1)
    planned = _one_planned_run(bundle)
    system = bundle.systems[planned.system]
    scenario = bundle.scenarios[planned.scenario]
    outcome = run_one(planned, system=system, scenario=scenario, runner=DryRunRunner(), dry_run=True)
    assert outcome.fidelity_report.valid is True
    assert outcome.fidelity_report.reasons == ()


# --------------------------------------------------------------------------- #
# Fidelity invalidation on a non-steady series, via the REAL changepoint function
# --------------------------------------------------------------------------- #


def test_fidelity_marks_invalid_when_steady_state_not_reached_via_real_changepoint() -> None:
    # Eight alternating blocks of 12 samples (10.0, 30.0, 10.0, ...): the
    # series keeps shifting mean right up to the last block, so with
    # minimum_steady_length=20 no segment is long enough to call "steady" --
    # this is exactly analysis.changepoint's own "never settling" fixture
    # (test_changepoint.py), reused here to prove harness.fidelity really
    # calls the real detect_steady_state rather than a local stand-in.
    import math

    series: list[float] = []
    for block in range(8):
        level = 10.0 if block % 2 == 0 else 30.0
        series.extend(level + 0.3 * math.sin(i) for i in range(12))

    # Confirm, independently, that analysis.changepoint itself calls this
    # "not reached" under the same parameters -- ties this test to the real
    # function's documented behaviour rather than an assumption about it.
    reference = detect_steady_state(series, min_segment_length=5, minimum_steady_length=20)
    assert reference.reached is False

    report = evaluate_fidelity(
        intended_rate_hz=20.0,
        achieved_rate_hz=20.1,
        dropped_iterations=0,
        queue_depth_samples=[1.0, 2.0, 1.5],
        max_queue_depth=100.0,
        generator_cpu_fraction=0.1,
        sut_cpu_fraction=0.4,
        throttle_event_count=0,
        steady_state_series=series,
        min_segment_length=5,
        minimum_steady_length=20,
    )
    assert report.valid is False
    assert any("steady_state" in reason for reason in report.reasons)
    assert report.steady_state.reached is False


# --------------------------------------------------------------------------- #
# First-window discard (ADR-0009)
# --------------------------------------------------------------------------- #


def test_first_window_is_discarded() -> None:
    series = list(range(180))  # 900s duration / 180 samples -> 5s per sample
    trimmed = _discard_first_window(series, duration_seconds=900.0, window_seconds=DEFAULT_WINDOW_SECONDS)
    # 300s window / 5s per sample = 60 samples discarded
    assert len(trimmed) == 180 - 60
    assert trimmed[0] == 60


def test_run_one_record_reports_first_window_discarded_seconds() -> None:
    bundle = _small_bundle(minimum_per_cell=1)
    planned = _one_planned_run(bundle)
    system = bundle.systems[planned.system]
    scenario = bundle.scenarios[planned.scenario]
    outcome = run_one(planned, system=system, scenario=scenario, runner=DryRunRunner(), dry_run=True)
    assert outcome.record["metrics"]["first_window_discarded_seconds"] == DEFAULT_WINDOW_SECONDS
    # trimmed series must be shorter than the full scenario would produce
    # untrimmed (duration_seconds=900 at a 5s sample period -> 180 samples)
    assert len(outcome.record["metrics"]["throughput_series"]) < 180


# --------------------------------------------------------------------------- #
# Energy attribution: hand-computed values
# --------------------------------------------------------------------------- #


def test_cpu_time_proportional_attribution_hand_computed() -> None:
    # 30 of 100 total CPU-seconds, over 200 J total -> 60 J attributed.
    assert energy.cpu_time_proportional_attribution(30.0, 100.0, 200.0) == pytest.approx(60.0)


def test_idle_active_split_hand_computed() -> None:
    # 10 W idle baseline over 60 s -> 600 J idle; 1000 J total -> 400 J active.
    split = energy.idle_active_split(total_joules=1000.0, idle_power_watts=10.0, duration_s=60.0)
    assert split.idle_joules == pytest.approx(600.0)
    assert split.active_joules == pytest.approx(400.0)


def test_idle_active_split_clamps_at_zero() -> None:
    # Idle baseline alone would exceed total_joules (measurement noise) -> active clamps to 0, never negative.
    split = energy.idle_active_split(total_joules=100.0, idle_power_watts=10.0, duration_s=60.0)
    assert split.active_joules == 0.0


def test_cpu_seconds_per_event_hand_computed() -> None:
    assert energy.cpu_seconds_per_event(10.0, 100) == pytest.approx(0.1)


def test_energy_readers_degrade_to_unavailable_never_fabricate() -> None:
    wall_plug = energy.read_wall_plug_meter(lambda: None)
    assert wall_plug.available is False
    assert wall_plug.joules is None

    rapl = energy.read_rapl(lambda path: None, is_root=lambda: False)
    assert rapl.available is False
    assert rapl.joules is None


# --------------------------------------------------------------------------- #
# collect.py: k6 summary and Prometheus range-query parsing
# --------------------------------------------------------------------------- #


def test_parse_k6_summary_fixture() -> None:
    fixture = {
        "state": {"testRunDurationMs": 60000.0},
        "metrics": {
            "dropped_iterations": {"values": {"count": 0}},
            "iterations": {"values": {"count": 1200}},
            "http_req_duration": {
                "values": {"med": 21.5, "p(90)": 34.0, "p(95)": 41.2, "p(99)": 63.9}
            },
        },
    }
    summary = collect.parse_k6_summary(fixture)
    assert summary.dropped_iterations == 0
    assert summary.iterations == 1200
    assert summary.achieved_rate_hz == pytest.approx(1200 / 60.0)
    assert summary.http_req_duration_p95 == pytest.approx(41.2)


def test_query_range_via_fake_transport() -> None:
    fixture = {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [
                {
                    "metric": {"instance": "collector-0"},
                    "values": [[1000.0, "1.5"], [1015.0, "1.6"], [1030.0, "1.55"]],
                }
            ],
        },
    }
    transport = FakeTransport(routes={"GET api/v1/query_range": fixture})
    http = HttpClient(base_url="http://prometheus.local:9090", transport=transport)
    result = collect.query_range(http, "ktwin_odte", start=1000.0, end=1030.0, step="15s")
    assert result.query == "ktwin_odte"
    assert result.values() == [1.5, 1.6, 1.55]
    assert len(transport.calls_for("GET", "api/v1/query_range")) == 1


# --------------------------------------------------------------------------- #
# Concurrent load, and the degradation injectors (ADR-0018)
# --------------------------------------------------------------------------- #


def _degradation_scenario(**overrides) -> ScenarioDef:
    base = dict(
        id="smart-city-5n-device-dropout",
        kind="degradation",
        label="dropout",
        workload="test-workload",
        contingent=False,
        duration_seconds=900.0,
        arrival_rate_profile={"type": "ramp", "start_rate_hz": 10.0, "end_rate_hz": 30.0},
        degradation_injector={"ref": "device-dropout", "onset_seconds": 300, "duration_seconds": 300},
        seed_policy={},
        serves={},
        generator={
            "http": {
                "tool": "k6", "config": "ramp.js",
                "cross_check_tool": "wrk2", "cross_check_config": "wrk2.sh",
            },
            "queue": {"tool": "emqtt-bench", "config": "dropout.json"},
        },
    )
    base.update(overrides)
    return ScenarioDef(**base)


_INJECTORS = {
    "device-dropout": InjectorDef(
        id="device-dropout", type="device_dropout", label="Device drop-out", default_target_fraction=0.2
    )
}


def test_the_cross_check_runs_outside_the_measurement_window() -> None:
    """wrk2 offers its own load at the same rate, so running it alongside k6
    would double the offered rate; leaving it inside the window would put a
    second generator's traffic inside every range query (ADR-0018)."""
    plan = build_load_plan(_degradation_scenario(), target_url="http://sut.test")
    assert any(cmd[0] == "k6" for cmd in plan.primary)
    assert len(plan.cross_check) == 1 and "wrk2.sh" in plan.cross_check[0]
    assert not any("wrk2" in " ".join(cmd) for cmd in plan.primary)


def test_a_dropout_splits_the_queue_generator_into_two_shards() -> None:
    injection = inject.build_injection_plan(_degradation_scenario(), _INJECTORS)
    plan = build_load_plan(_degradation_scenario(), injection=injection)
    queue = [" ".join(cmd) for cmd in plan.primary if "emqtt-bench/invoke.sh" in " ".join(cmd)]
    assert len(queue) == 2
    assert any("--rate-scale 0.8" in cmd and "--blackout-start" not in cmd for cmd in queue)
    assert any("--rate-scale 0.2" in cmd and "--blackout-start 300" in cmd for cmd in queue)


def test_a_scenario_with_no_injector_keeps_one_queue_command() -> None:
    plan = build_load_plan(_degradation_scenario(degradation_injector=None))
    queue = [cmd for cmd in plan.primary if "emqtt-bench/invoke.sh" in " ".join(cmd)]
    assert len(queue) == 1
    assert not any("--rate-scale" in " ".join(cmd) for cmd in plan.primary)


def test_trace_replay_uses_one_persistent_mqtt_publisher() -> None:
    scenario = _degradation_scenario(
        degradation_injector=None,
        generator={"http": None, "queue": {"tool": "mqtt-replay", "config": "trace.json"}},
    )
    plan = build_load_plan(scenario)
    assert plan.primary == (("python3", "experiments/configs/mqtt-replay/replay.py", "trace.json"),)


def test_primary_generators_run_concurrently_not_back_to_back() -> None:
    """Until 13/09/2026 every load command ran sequentially, so a 900 s
    scenario with two generators produced an 1800 s window in which the two
    loads never coincided -- and a drop-out firing 300 s in would have fired
    while no device was publishing at all."""
    import threading

    barrier = threading.Barrier(2, timeout=5.0)

    class _RendezvousRunner(DryRunRunner):
        def run(self, argv, *, timeout=None, env=None, cwd=None):
            # Deadlocks (and fails the test) unless both primary generators
            # are genuinely in flight at the same moment.
            if "ramp.js" in " ".join(argv) or "invoke.sh" in " ".join(argv):
                barrier.wait()
            return super().run(argv, timeout=timeout, env=env, cwd=cwd)

    scenario = _degradation_scenario(
        degradation_injector=None,
        generator={"http": {"tool": "k6", "config": "ramp.js"}, "queue": {"tool": "e", "config": "q.json"}},
    )
    plan = build_load_plan(scenario)
    results = _run_concurrently(plan.primary, runner=_RendezvousRunner(), timeout=5.0)
    assert len(results) == 2


def test_concurrent_results_come_back_in_command_order() -> None:
    runner = DryRunRunner(scripts={"first": ScriptedResponse(stdout="A"), "second": ScriptedResponse(stdout="B")})
    results = _run_concurrently([["first"], ["second"]], runner=runner, timeout=1.0)
    assert [r.stdout for r in results] == ["A", "B"]


def test_a_degradation_run_without_an_injector_registry_raises(tmp_path: Path) -> None:
    """Rather than running undegraded under a degradation scenario's name."""
    planned = PlannedRun(
        run_id="r1", cell_id="c1", system="system-a", scenario="smart-city-5n-device-dropout",
        seed=1, block_index=0, position_in_block=0, repetition_index=1,
    )
    with pytest.raises(inject.InjectionError):
        run_one(
            planned, system=_system("system-a"), scenario=_degradation_scenario(),
            runner=DryRunRunner(), dry_run=True, injectors={},
        )


def test_a_dry_run_degradation_still_records_an_injection() -> None:
    planned = PlannedRun(
        run_id="r1", cell_id="c1", system="system-a", scenario="smart-city-5n-device-dropout",
        seed=1, block_index=0, position_in_block=0, repetition_index=1,
    )
    outcome = run_one(
        planned, system=_system("system-a"), scenario=_degradation_scenario(),
        runner=DryRunRunner(), dry_run=True, injectors=_INJECTORS,
    )
    injection = outcome.record["fidelity"]["injection"]
    assert injection["applied"] is True
    assert "synthetic" in injection["source"], "a dry run injects nothing and must say so"
    assert outcome.record["fidelity"]["synthetic"] is True


def test_every_run_record_carries_an_injection_field_even_when_there_is_none() -> None:
    """Its absence would otherwise be indistinguishable from an injection
    this field was added too late to capture."""
    planned = PlannedRun(
        run_id="r1", cell_id="c1", system="system-a", scenario="s",
        seed=1, block_index=0, position_in_block=0, repetition_index=1,
    )
    outcome = run_one(
        planned, system=_system("system-a"), scenario=_scenario("s"),
        runner=DryRunRunner(), dry_run=True,
    )
    assert "injection" in outcome.record["fidelity"]
    assert outcome.record["fidelity"]["injection"] is None


# --------------------------------------------------------------------------- #
# Pre-run queue gate (ADR-0023)
# --------------------------------------------------------------------------- #


class _QueueRunner:
    """Answers `rabbitmqctl list_queues` from a script of successive
    backlogs, and records purges."""

    def __init__(self, backlogs):
        self._backlogs = list(backlogs)
        self.purged = []

    def run(self, argv, **kwargs):
        if "list_queues" in argv:
            backlog = self._backlogs.pop(0) if len(self._backlogs) > 1 else self._backlogs[0]
            out = "".join(f"{name}\t{r}\t{u}\n" for name, (r, u) in backlog.items())
            return CompletedCommand(0, out, "", 0.0)
        if "purge_queue" in argv:
            self.purged.append(argv[-1])
            return CompletedCommand(0, "", "", 0.0)
        return CompletedCommand(1, "", "unexpected", 0.0)


def _fake_clock():
    now = [0.0]
    return (lambda: now[0]), (lambda s: now.__setitem__(0, now[0] + s))


def test_queue_gate_returns_at_once_on_an_empty_broker() -> None:
    from harness.run import _drain_queues_before_run

    clock, sleep = _fake_clock()
    runner = _QueueRunner([{"a": (0, 0), "mqtt-dispatcher-queue": (0, 0)}])
    gate = _drain_queues_before_run(runner, "ktwin", clock=clock, sleep=sleep)
    assert gate["waited_seconds"] == 0.0
    assert gate["initial_backlog"] == {} and gate["purged_ready_messages"] == {}
    assert runner.purged == []


def test_queue_gate_waits_for_a_backlog_that_drains() -> None:
    from harness.run import _drain_queues_before_run

    clock, sleep = _fake_clock()
    runner = _QueueRunner([{"q": (900, 100)}, {"q": (300, 100)}, {"q": (0, 0)}])
    gate = _drain_queues_before_run(runner, "ktwin", poll_seconds=15.0, clock=clock, sleep=sleep)
    assert gate["waited_seconds"] == 30.0
    assert gate["initial_backlog"] == {"q": {"ready": 900, "unacknowledged": 100}}
    assert gate["purged_ready_messages"] == {} and runner.purged == []


def test_queue_gate_purges_what_is_left_at_the_timeout_and_records_it() -> None:
    # Regression (26/09/2026): steady-ramp left ~8,000 messages in the
    # off-street-parking queue, and the next run -- another arm -- started on
    # top of them.
    from harness.run import _drain_queues_before_run

    clock, sleep = _fake_clock()
    runner = _QueueRunner([{"offstreet": (8000, 100), "clean": (0, 0)}, {"offstreet": (7900, 100), "clean": (0, 0)}])
    gate = _drain_queues_before_run(runner, "ktwin", timeout_seconds=60.0, poll_seconds=15.0, clock=clock, sleep=sleep)
    assert runner.purged == ["offstreet"]
    assert gate["purged_ready_messages"] == {"offstreet": 7900}
    assert gate["unacknowledged_at_start"] == {"offstreet": 100}
    assert gate["waited_seconds"] == 60.0


def test_queue_gate_refuses_to_run_when_rabbitmq_cannot_be_listed() -> None:
    from harness.run import _drain_queues_before_run

    class Broken:
        def run(self, argv, **kwargs):
            return CompletedCommand(1, "", "connection refused", 0.0)

    with pytest.raises(RuntimeError, match="cannot list RabbitMQ queues"):
        _drain_queues_before_run(Broken(), "ktwin")


def test_queue_gate_result_lands_in_the_run_record() -> None:
    from harness.matrix import expand_plan

    bundle = _small_bundle(minimum_per_cell=1)
    planned = expand_plan(bundle, seed=1)[0]
    gate = {"purged_ready_messages": {"q": 5}, "waited_seconds": 600.0}
    outcome = run_one(
        planned, system=bundle.systems[planned.system], scenario=bundle.scenarios[planned.scenario],
        runner=DryRunRunner(), dry_run=True, pre_run_queue_gate=gate,
    )
    assert outcome.record["fidelity"]["pre_run_queue_gate"] == gate


def test_a_missing_arm_prerequisite_stops_the_campaign_before_any_run() -> None:
    # 27/09/2026: keda-reactive-strongest's HTTP management Secret had never
    # been provisioned on the measurement machine, so the smoke campaign ran
    # every earlier arm, then failed that arm's reconcile every 10 minutes.
    from harness.matrix import SystemDef
    from harness.run import _verify_arm_prerequisites
    from harness.runner import CompletedCommand

    def arm(system_id, flags):
        return SystemDef(id=system_id, label=system_id, role="baseline", contingent=False, selects={"flags": flags})

    drain_time = arm("keda-reactive-strongest", {"keda_scaling_mode": "ExpectedQueueConsumptionTime"})
    rule = arm("ours-rule", {"eac_enabled": True})

    class Runner:
        def __init__(self, stdout):
            self.stdout, self.calls = stdout, []

        def run(self, argv, *, timeout=None, env=None, cwd=None):
            self.calls.append(list(argv))
            return CompletedCommand(0 if self.stdout else 1, self.stdout, "" if self.stdout else "NotFound", 0.0)

    absent = Runner("")
    with pytest.raises(RuntimeError, match="ktwin-rabbitmq-management-conn-http.*keda-reactive-strongest"):
        _verify_arm_prerequisites([rule, drain_time], absent, "ktwin")
    assert absent.calls == [["kubectl", "-n", "ktwin", "get", "secret", "ktwin-rabbitmq-management-conn-http",
                             "-o", "jsonpath={.data.host}"]]

    _verify_arm_prerequisites([rule, drain_time], Runner("aHR0cDovLw=="), "ktwin")
    unused = Runner("")
    _verify_arm_prerequisites([rule], unused, "ktwin")
    assert unused.calls == [], "a plan without that arm must not require its Secret"


def test_run_records_name_each_interfaces_execution_mode() -> None:
    # 27/09/2026: whether a hybrid run switched modes could not be read
    # back from its record. Descriptive only: no fidelity check hangs off it.
    from harness.run import _twin_interface_modes

    listing = json.dumps({"items": [
        {"metadata": {"name": "city-pole"}, "spec": {"executionMode": "microservice"},
         "status": {"observedExecutionMode": "serverless"}},
    ]})
    command = "kubectl get twininterfaces -n ktwin -o json"
    modes = _twin_interface_modes(DryRunRunner(scripts={command: ScriptedResponse(stdout=listing)}), "ktwin")
    assert modes == {"available": True,
                     "interfaces": {"city-pole": {"spec": "microservice", "observed": "serverless"}}}
    failed = _twin_interface_modes(DryRunRunner(scripts={command: ScriptedResponse(returncode=1, stderr="forbidden")}), "ktwin")
    assert failed["available"] is False and "forbidden" in failed["detail"]


def test_the_git_probe_lifts_the_ownership_check() -> None:
    """The campaign service runs as root against a checkout softwarelab owns;
    without safe.directory every campaign-1 record got the placeholder SHA."""
    runner = DryRunRunner(scripts={"rev-parse": ScriptedResponse(stdout="bbf0243df1e2\n")})
    assert collect.get_git_sha(runner) == "bbf0243df1e2"
    assert runner.calls[0]["argv"][:3] == ["git", "-c", "safe.directory=*"]
    refused = DryRunRunner(scripts={"rev-parse": ScriptedResponse(returncode=128, stderr="dubious ownership")})
    assert collect.get_git_sha(refused) == "0000000unknown"


def test_image_digests_come_from_the_running_pods_and_are_never_guessed() -> None:
    pods = {"items": [
        {"status": {"containerStatuses": [
            {"image": "dev.local/eac:0.1.0", "imageID": "sha256:aa"},
            {"image": "dev.local/collector:0.1.0", "imageID": "sha256:bb"},
        ]}},
        {"status": {"initContainerStatuses": [{"image": "dev.local/eac:0.1.0", "imageID": "sha256:cc"}],
                    "containerStatuses": [{"image": "dev.local/collector:0.1.0", "imageID": "sha256:bb"}]}},
    ]}
    runner = DryRunRunner(scripts={"get pods": ScriptedResponse(stdout=json.dumps(pods))})
    assert collect.get_image_digests(runner) == {
        "dev.local/collector:0.1.0": "sha256:bb",
        "dev.local/eac:0.1.0": "sha256:aa,sha256:cc",
    }
    assert collect.get_image_digests(DryRunRunner(scripts={"get pods": ScriptedResponse(returncode=1)})) == {}
    assert collect.get_image_digests(DryRunRunner()) == {}  # synthetic payload: no items, no digests


def test_campaign_two_scenarios_reach_the_publisher_with_their_cadence_and_injection() -> None:
    from harness.matrix import load_injectors, load_scenarios
    from harness.run import build_load_plan

    scenarios = load_scenarios("experiments/matrix/scenarios.json")
    injectors = load_injectors("experiments/scenarios/degradation-injectors.json")
    degradation = scenarios["smart-city-1n-work-degradation"]
    plan = inject.build_injection_plan(degradation, injectors)
    assert plan.type == "work_scaling" and plan.factor == 2.0 and plan.mechanism == "generator"
    argv = build_load_plan(degradation, injection=plan, arrival_seed=7).primary[0]
    assert argv[argv.index("--cadence") + 1] == "experiments/scenarios/smart-city-cadence-c2.json"
    assert argv[argv.index("--work-scale-factor") + 1] == "2.0"
    assert argv[argv.index("--work-scale-start") + 1] == "300"
    assert argv[argv.index("--injection-id") + 1] == "work-scaling"
    # campaign 1 scenarios keep their argv: the default cadence is not passed
    assert "--cadence" not in build_load_plan(scenarios["smart-city-1n-steady-ramp"]).all_commands()[-1]
    assert inject.first_burst_onset_seconds(scenarios["smart-city-1n-capacity-burst"].arrival_rate_profile, 1800) == 300.0


def test_a_work_scaling_factor_must_degrade() -> None:
    from dataclasses import replace

    from harness.matrix import load_injectors, load_scenarios

    scenarios = load_scenarios("experiments/matrix/scenarios.json")
    injectors = load_injectors("experiments/scenarios/degradation-injectors.json")
    degradation = scenarios["smart-city-1n-work-degradation"]
    flat = replace(degradation, degradation_injector={**degradation.degradation_injector, "factor_override": 1.0})
    with pytest.raises(inject.InjectionError):
        inject.build_injection_plan(flat, injectors)
