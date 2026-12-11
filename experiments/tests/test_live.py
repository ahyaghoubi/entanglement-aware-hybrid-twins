"""Tests for the real (non-dry-run) collection path, harness/live.py.

Every test here drives the *real* code with a ``FakeTransport`` standing in
for Prometheus and an in-memory ``read_text`` standing in for the host's
cgroup/sysfs tree -- no cluster, no sockets, no reimplementation of the
logic under test.

The property these tests exist to pin down is the one that is easy to break
and impossible to notice afterwards: **an input that was not measured must
never reach a run record as a number.** It must be absent from ``metrics``
and it must fail its own fidelity monitor.
"""

from __future__ import annotations

import json
from urllib.parse import unquote_plus

import pytest

from harness import live, run as run_module
from harness.fidelity import evaluate_fidelity
from harness.matrix import PlannedRun, ScenarioDef, SystemDef
from harness.runner import DryRunRunner, ScriptedResponse
from ktwin_common.httpclient import FakeTransport, HttpClient


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


def _scenario(**overrides) -> ScenarioDef:
    base = dict(
        id="smart-city-1n-steady-ramp",
        kind="load_shape",
        label="steady ramp",
        workload="smart-city-1n",
        contingent=False,
        duration_seconds=900.0,
        arrival_rate_profile={"type": "ramp", "start_rate_hz": 5.0, "end_rate_hz": 40.0, "shape": "linear"},
        degradation_injector=None,
        seed_policy={},
        serves={},
        generator={
            "http": {
                "tool": "k6",
                "config": "experiments/configs/k6/ramp.js",
                "cross_check_tool": "wrk2",
                "cross_check_config": "experiments/configs/wrk2/invoke.sh",
            },
            "queue": {"tool": "emqtt-bench", "config": "experiments/configs/emqtt-bench/steady-ramp.json"},
        },
    )
    base.update(overrides)
    return ScenarioDef(**base)


def _matrix(query: str, values: list[tuple[float, float]]) -> dict:
    return {
        "status": "success",
        "data": {"resultType": "matrix", "result": [{"metric": {}, "values": [[t, str(v)] for t, v in values]}]},
    }


def _empty_matrix() -> dict:
    return {"status": "success", "data": {"resultType": "matrix", "result": []}}


def _prometheus(routes: dict | None = None, *, default_empty: bool = True) -> HttpClient:
    transport = FakeTransport(
        routes=routes or {},
        default=(200, _empty_matrix()) if default_empty else None,
    )
    return HttpClient(base_url="http://prometheus.test:9090", transport=transport)


K6_SUMMARY = {
    "state": {"testRunDurationMs": 900_000.0},
    "metrics": {
        "iterations": {"values": {"count": 20250.0}},
        "dropped_iterations": {"values": {"count": 0.0}},
        "http_req_failed": {"values": {"rate": 0.0}},
        "http_req_duration": {
            "values": {"med": 18.5, "p(90)": 31.0, "p(95)": 44.0, "p(99)": 88.0}
        },
    },
}


# --------------------------------------------------------------------------- #
# Provenance: unavailable is never zero
# --------------------------------------------------------------------------- #


def test_every_input_unavailable_is_reported_as_unavailable_not_zero() -> None:
    """A cluster scraping nothing and a host with no cpusets: every input
    must come back unavailable, and not one of them may be a number."""
    data = live.collect_live_run_data(
        scenario=_scenario(),
        config=live.CollectionConfig(),
        http=_prometheus(),
        read_text=lambda path: None,
        load_stdout=[""],
        window_start=1000.0,
        window_end=1900.0,
        throttle_count_before=None,
        throttle_count_after=None,
        cpu_before={},
        cpu_after={},
    )
    flat = data.data()
    for name in (
        "achieved_rate_hz", "dropped_iterations", "latency_p50_ms", "latency_p95_ms",
        "generator_cpu_fraction", "sut_cpu_fraction", "throttle_event_count",
        "cpu_seconds", "events_processed",
    ):
        assert flat[name] is None, f"{name} should be unavailable, got {flat[name]!r}"
    assert flat["throughput_series"] == []
    assert flat["queue_depth_samples"] == []
    # The two genuinely-known inputs are the scenario's own target rate and
    # the configured bounds -- neither is a measurement, and both say so.
    assert flat["intended_rate_hz"] == pytest.approx(22.5)
    assert data.scalars["intended_rate_hz"].source == "scenario"
    assert data.scalars["max_queue_depth"].source == "config"


def test_unavailable_inputs_are_named_in_provenance_with_the_query_that_failed() -> None:
    data = live.collect_live_run_data(
        scenario=_scenario(),
        config=live.CollectionConfig(),
        http=_prometheus(),
        read_text=lambda path: None,
        load_stdout=[""],
        window_start=1000.0,
        window_end=1900.0,
        throttle_count_before=None,
        throttle_count_after=None,
        cpu_before={},
        cpu_after={},
    )
    provenance = data.provenance()
    assert "cpu_seconds" in provenance["unavailable"]
    detail = provenance["scalars"]["cpu_seconds"]["detail"]
    assert "container_cpu_usage_seconds_total" in detail, "provenance must carry the exact PromQL attempted"
    assert provenance["scalars"]["cpu_seconds"]["available"] is False


def test_unmeasured_inputs_fail_their_fidelity_monitor_rather_than_passing() -> None:
    report = evaluate_fidelity(
        intended_rate_hz=22.5,
        achieved_rate_hz=None,
        dropped_iterations=None,
        queue_depth_samples=[],
        max_queue_depth=1000.0,
        generator_cpu_fraction=None,
        sut_cpu_fraction=None,
        throttle_event_count=None,
        steady_state_series=[],
    )
    assert not report.valid
    failed = {c.name for c in report.checks if not c.passed}
    assert "achieved_vs_intended_arrival_rate" in failed
    assert "dropped_iterations_zero" in failed
    assert "generator_vs_sut_cpu" in failed
    assert "no_throttling_thermal_events" in failed
    assert all("not measured" in c.detail for c in report.checks if c.name in failed - {"queue_depth_bounds", "steady_state_reached"})


# --------------------------------------------------------------------------- #
# Real sources, read correctly
# --------------------------------------------------------------------------- #


def test_k6_summary_is_recovered_from_stdout_amongst_other_output() -> None:
    """k6 writes its progress output to the same stream as handleSummary's
    payload, so the parser must find the JSON object rather than assume the
    whole stream is one."""
    stdout = "running (15m00.0s), 00/50 VUs\n" + json.dumps(K6_SUMMARY) + "\n"
    summary = live._k6_summary_from_stdout(stdout)
    assert summary is not None
    assert summary.iterations == 20250
    assert summary.dropped_iterations == 0
    assert summary.achieved_rate_hz == pytest.approx(22.5)
    assert summary.http_req_duration_p99 == pytest.approx(88.0)


def test_k6_summary_absent_returns_none_not_a_zero_valued_summary() -> None:
    assert live._k6_summary_from_stdout("no json here at all") is None
    assert live._k6_summary_from_stdout('{"not": "a summary"}') is None


def test_http_scenario_takes_rate_and_latency_from_k6_not_prometheus() -> None:
    data = live.collect_live_run_data(
        scenario=_scenario(),
        config=live.CollectionConfig(),
        http=_prometheus(),
        read_text=lambda path: None,
        load_stdout=[json.dumps(K6_SUMMARY)],
        window_start=1000.0,
        window_end=1900.0,
        throttle_count_before=None,
        throttle_count_after=None,
        cpu_before={},
        cpu_after={},
    )
    assert data.scalars["achieved_rate_hz"].source == "k6"
    assert data.scalars["achieved_rate_hz"].value == pytest.approx(22.5)
    assert data.scalars["latency_p95_ms"].source == "k6"
    assert data.scalars["latency_p95_ms"].value == pytest.approx(44.0)
    assert data.scalars["http_failed_rate"].value == 0.0
    assert data.scalars["queue_achieved_rate_hz"].value is None
    assert data.scalars["dropped_iterations"].value is None


def test_mixed_generator_requires_mqtt_counters_and_gates_each_path() -> None:
    stdout = json.dumps(K6_SUMMARY)
    data = live.collect_live_run_data(
        scenario=_scenario(), config=live.CollectionConfig(), http=_prometheus(),
        read_text=lambda path: None,
        load_stdout=[stdout, "pub_succ(total): 18000\npub_fail(total): 2\n"],
        window_start=1000.0, window_end=1900.0,
        throttle_count_before=None, throttle_count_after=None, cpu_before={}, cpu_after={},
    )
    assert data.scalars["queue_achieved_rate_hz"].value == pytest.approx(20.0)
    assert data.scalars["dropped_iterations"].value == 2
    rate = evaluate_fidelity(
        intended_rate_hz=22.5, achieved_rate_hz=22.5,
        queue_achieved_rate_hz=20.0, check_queue_rate=True,
        dropped_iterations=2, queue_depth_samples=[1] * 30, max_queue_depth=100,
        generator_cpu_fraction=0.1, sut_cpu_fraction=0.4, throttle_event_count=0,
        steady_state_series=[20] * 30,
    )
    assert {c.name for c in rate.checks if not c.passed} >= {
        "queue_achieved_vs_intended_arrival_rate", "dropped_iterations_zero"
    }


def test_burst_mean_includes_all_burst_windows() -> None:
    profile = {"type": "burst", "baseline_rate_hz": 5, "burst_rate_hz": 40,
               "burst_duration_seconds": 30, "burst_count": 4}
    assert live.intended_rate_hz(profile, duration_seconds=900).value == pytest.approx(8700 / 900)


def test_http_failures_invalidate_even_when_k6_keeps_its_rate() -> None:
    report = evaluate_fidelity(
        intended_rate_hz=20, achieved_rate_hz=20, dropped_iterations=0,
        queue_depth_samples=[0] * 30, max_queue_depth=100,
        generator_cpu_fraction=0.1, sut_cpu_fraction=0.4, throttle_event_count=0,
        steady_state_series=[20] * 30, http_failed_rate=0.02, check_http_failures=True,
    )
    assert "http_requests_successful" in {c.name for c in report.checks if not c.passed}


def test_queue_only_scenario_takes_the_achieved_rate_from_the_publisher() -> None:
    """A scenario with no HTTP generator has no k6 summary; its publisher's
    own counters are then the achieved rate, labelled as such, and the rate
    the collector observed stays what it is: the SUT's throughput."""
    scenario = _scenario(
        generator={"http": None, "queue": {"tool": "emqtt-bench", "config": "x.json"}}
    )
    def _answer_event_rate_only(req):
        query = unquote_plus(req[1])
        payload = (
            _matrix("event_rate", [(1.0, 15.0), (2.0, 15.0), (3.0, 15.0)])
            if "rate(ktwin_observation_seconds_count" in query and "increase(" not in query
            else _empty_matrix()
        )
        return 200, {"content-type": "application/json"}, json.dumps(payload).encode()

    http = _prometheus({"GET /api/v1/query_range": _answer_event_rate_only})
    data = live.collect_live_run_data(
        scenario=scenario,
        config=live.CollectionConfig(),
        http=http,
        read_text=lambda path: None,
        load_stdout=["pub_succ(total): 18000\npub_fail(total): 0\n"],
        window_start=1000.0,
        window_end=1900.0,
        throttle_count_before=None,
        throttle_count_after=None,
        cpu_before={},
        cpu_after={},
    )
    # Offered 18000 over 900 s = 20 Hz; the SUT delivered only 15 Hz. The
    # validity gate must see what was offered (ADR-0016 decision 4), never
    # the SUT's delivery (regression, 26/09/2026).
    achieved = data.scalars["achieved_rate_hz"]
    assert achieved.source == "mqtt-publisher"
    assert achieved.value == pytest.approx(20.0)
    assert tuple(data.series["throughput_series"].values) == (15.0, 15.0, 15.0)
    dropped = data.scalars["dropped_iterations"]
    assert dropped.source == "emqtt-bench"
    assert dropped.value == 0.0


def test_emqtt_bench_counters_are_parsed_and_absent_ones_stay_none() -> None:
    parsed = live.parse_emqtt_bench_output("pub_succ(total): 900\npub_fail(total): 12\n")
    assert parsed.published == 900
    assert parsed.failed == 12
    assert live.parse_emqtt_bench_output("nothing useful").published is None


def test_trace_replay_has_no_intended_rate_and_says_so() -> None:
    """docs/evaluation.md's arrival-rate monitor compares against a single
    target rate, which a replayed trace does not have. The synthetic path
    uses a labelled placeholder; a real run must not."""
    measurement = live.intended_rate_hz({"type": "trace_replay", "trace_source": "huawei"})
    assert not measurement.available
    assert "no single target arrival rate" in measurement.detail


# --------------------------------------------------------------------------- #
# cpuset accounting
# --------------------------------------------------------------------------- #


def test_cpu_fraction_normalises_by_the_cpusets_own_core_count() -> None:
    """Four CPU-seconds burned in one second across four cores is 100%
    busy, not 400% -- the fidelity monitor's bound is a fraction."""
    measurement = live.cpu_fraction(
        name="generator_cpu_fraction",
        before=100.0, after=104.0,
        elapsed_seconds=1.0, cpu_count=4,
        cgroup_path="/sys/fs/cgroup/generator.slice",
    )
    assert measurement.value == pytest.approx(1.0)
    assert measurement.source == "cgroup"


def test_cpuset_cpu_count_parses_ranges_and_lists() -> None:
    files = {"/cg/cpuset.cpus": "0-3,8,10-11\n"}
    assert live.read_cpuset_cpu_count(files.get, cgroup_path="/cg") == 7
    assert live.read_cpuset_cpu_count(lambda p: None, cgroup_path="/cg") is None
    assert live.read_cpuset_cpu_count(lambda p: "not-a-list", cgroup_path="/cg") is None


def test_cpu_fraction_of_zero_is_unavailable_not_zero() -> None:
    # Regression (26/09/2026): read from a cgroup nothing ran in, the delta
    # is 0 and would have been recorded as a measured 0.0, passing the
    # generator-versus-SUT monitor on a reading of nothing.
    measurement = live.cpu_fraction(
        name="generator_cpu_fraction", before=12.5, after=12.5,
        elapsed_seconds=900.0, cpu_count=4, cgroup_path="/sys/fs/cgroup/generator.slice",
    )
    assert not measurement.available
    assert "did not run in this cgroup" in measurement.detail


def test_cpuset_cpus_treats_empty_as_unpinned() -> None:
    assert live.read_cpuset_cpus({"/cg/cpuset.cpus": "\n"}.get, cgroup_path="/cg") is None
    assert live.read_cpuset_cpus({"/cg/cpuset.cpus": "4-11\n"}.get, cgroup_path="/cg") == tuple(range(4, 12))


def test_cgroup_set_readers_are_all_or_nothing() -> None:
    files = {
        "/a/cpu.stat": "usage_usec 2000000\n", "/a/cpuset.cpus": "4-11\n",
        "/b/cpu.stat": "usage_usec 3000000\n", "/b/cpuset.cpus": "4-11\n",
    }
    assert live.read_cgroup_set_cpu_seconds(files.get, cgroup_paths=("/a", "/b")) == pytest.approx(5.0)
    # Two node containers on one CPU list: capacity is the union, not the sum.
    assert live.read_cgroup_set_cpus(files.get, cgroup_paths=("/a", "/b")) == tuple(range(4, 12))
    assert live.read_cgroup_set_cpu_seconds(files.get, cgroup_paths=("/a", "/missing")) is None
    assert live.read_cgroup_set_cpu_seconds(files.get, cgroup_paths=()) is None
    files["/b/cpuset.cpus"] = ""
    assert live.read_cgroup_set_cpus(files.get, cgroup_paths=("/a", "/b")) is None


def test_cgroup_is_populated_reads_cgroup_events() -> None:
    assert live.cgroup_is_populated({"/a/cgroup.events": "populated 1\nfrozen 0\n"}.get, cgroup_path="/a")
    assert not live.cgroup_is_populated({"/a/cgroup.events": "populated 0\nfrozen 0\n"}.get, cgroup_path="/a")
    assert not live.cgroup_is_populated(lambda p: None, cgroup_path="/a")


def _docker(ps: str, inspect: str, *, inspect_rc: int = 0) -> DryRunRunner:
    return DryRunRunner(
        scripts={
            "docker ps": ScriptedResponse(stdout=ps),
            "docker inspect": ScriptedResponse(returncode=inspect_rc, stdout=inspect),
        }
    )


def test_resolve_k3d_node_cgroups_cuts_the_k3s_init_child() -> None:
    # Shapes copied from the measurement machine (26/09/2026): the server and
    # agent init PIDs sit in <scope>/init, the load balancer's in the scope.
    files = {
        "/proc/10/cgroup": "0::/system.slice/docker-aaaa1111.scope/init\n",
        "/proc/20/cgroup": "0::/system.slice/docker-bbbb2222.scope\n",
    }
    runner = _docker("aaaa\nbbbb\n", "aaaa1111 10\nbbbb2222 20\n")
    assert live.resolve_k3d_node_cgroups(runner, files.get, cluster="ktwin-thesis") == (
        "/sys/fs/cgroup/system.slice/docker-aaaa1111.scope",
        "/sys/fs/cgroup/system.slice/docker-bbbb2222.scope",
    )
    assert "label=k3d.cluster=ktwin-thesis" in runner.calls[0]["argv"]


def test_resolve_k3d_node_cgroups_is_none_on_any_failure() -> None:
    files = {"/proc/10/cgroup": "0::/system.slice/docker-aaaa1111.scope/init\n"}
    assert live.resolve_k3d_node_cgroups(_docker("", ""), files.get) is None
    assert live.resolve_k3d_node_cgroups(_docker("aaaa\n", "", inspect_rc=1), files.get) is None
    # A stopped container reports PID 0.
    assert live.resolve_k3d_node_cgroups(_docker("aaaa\n", "aaaa1111 0\n"), files.get) is None
    # A cgroup path that does not name the container cannot be trusted.
    other = {"/proc/10/cgroup": "0::/user.slice/something-else.scope\n"}
    assert live.resolve_k3d_node_cgroups(_docker("aaaa\n", "aaaa1111 10\n"), other.get) is None
    # One of two containers unresolvable: the whole set is None, never a subset.
    assert live.resolve_k3d_node_cgroups(_docker("aaaa\nbbbb\n", "aaaa1111 10\nbbbb2222 30\n"), files.get) is None


def test_collection_config_loads_sut_cgroup_paths_as_a_tuple() -> None:
    config = live.CollectionConfig.from_mapping({"sut_cgroup_paths": ["/a", "/b"], "k3d_cluster": "other"})
    assert config.sut_cgroup_paths == ("/a", "/b")
    assert config.k3d_cluster == "other"
    with pytest.raises(ValueError):
        live.CollectionConfig.from_mapping({"sut_cgroup_path": "/sys/fs/cgroup/k3d.cpuset"})


def test_cpu_fraction_is_unavailable_when_the_cpuset_does_not_exist() -> None:
    measurement = live.cpu_fraction(
        name="sut_cpu_fraction", before=None, after=None,
        elapsed_seconds=900.0, cpu_count=None, cgroup_path="/sys/fs/cgroup/system.slice/docker-x.scope",
    )
    assert not measurement.available
    assert measurement.source == "unavailable"


def _cpu_tree(present: str, counts: dict[int, tuple[str, str]]) -> dict[str, str]:
    files = {f"{live.CPU_SYSFS_ROOT}/present": present}
    for cpu, (core, package) in counts.items():
        base = f"{live.CPU_SYSFS_ROOT}/cpu{cpu}/thermal_throttle"
        files[f"{base}/core_throttle_count"] = core
        files[f"{base}/package_throttle_count"] = package
    return files


def test_throttle_count_sums_core_and_package_over_every_cpu() -> None:
    files = _cpu_tree("0-2\n", {0: ("1\n", "2\n"), 1: ("0\n", "0\n"), 2: ("30\n", "40\n")})
    assert live.read_throttle_count(files.get) == 73


def test_throttle_on_a_cpu_other_than_cpu0_is_visible() -> None:
    # Regression (26/09/2026): only cpu0's core counter was read. On the
    # measurement machine cpu0 had 5281 events and cpu6 47442.
    before = _cpu_tree("0-1", {0: ("5", "5"), 1: ("9", "9")})
    after = _cpu_tree("0-1", {0: ("5", "5"), 1: ("10", "9")})
    assert live.read_throttle_count(after.get) - live.read_throttle_count(before.get) == 1


def test_throttle_count_is_unavailable_when_any_cpu_is_unreadable() -> None:
    files = _cpu_tree("0-1", {0: ("1", "1"), 1: ("1", "1")})
    del files[f"{live.CPU_SYSFS_ROOT}/cpu1/thermal_throttle/package_throttle_count"]
    assert live.read_throttle_count(files.get) is None
    assert live.read_throttle_count(lambda p: None) is None
    assert live.read_throttle_count(_cpu_tree("0", {0: ("garbage", "1")}).get) is None


def test_parse_cpu_list() -> None:
    assert live.parse_cpu_list("0-3,8\n") == (0, 1, 2, 3, 8)
    assert live.parse_cpu_list("5") == (5,)
    assert live.parse_cpu_list("") is None
    assert live.parse_cpu_list(None) is None
    assert live.parse_cpu_list("3-1") is None
    assert live.parse_cpu_list("a-b") is None


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #


def test_collection_config_rejects_unknown_keys_and_unknown_queries() -> None:
    with pytest.raises(ValueError, match="unknown key"):
        live.CollectionConfig.from_mapping({"prometheus_url": "http://x"})
    with pytest.raises(ValueError, match="unknown query name"):
        live.CollectionConfig.from_mapping({"queries": {"not_a_query": "up"}})


def test_collection_config_query_override_keeps_the_other_defaults() -> None:
    config = live.CollectionConfig.from_mapping(
        {"namespace": "other", "queries": {"queue_depth": 'sum(my_queue_depth{{ns="{ns}"}})'}}
    )
    assert config.render("queue_depth", window_seconds=900) == 'sum(my_queue_depth{ns="other"})'
    assert "ktwin_observation_seconds_count" in config.render("event_rate", window_seconds=900)


def test_render_fills_window_and_quantile() -> None:
    config = live.CollectionConfig()
    rendered = config.render("latency_quantile", window_seconds=900.0, quantile=0.95)
    assert rendered.startswith("histogram_quantile(0.95,")
    assert config.render("events_total", window_seconds=900.0).endswith("[900s]))")


# --------------------------------------------------------------------------- #
# run_one, end to end, with no cluster
# --------------------------------------------------------------------------- #


def _planned() -> PlannedRun:
    return PlannedRun(
        run_id="run-0001", cell_id="cell-1", system="ktwin-vanilla",
        scenario="smart-city-1n-steady-ramp", repetition_index=0, seed=42,
        block_index=0, position_in_block=0,
    )


def _system() -> SystemDef:
    return SystemDef(
        id="ktwin-vanilla", label="KTWIN vanilla", role="baseline", contingent=False, selects={}
    )


def test_run_one_real_path_no_longer_raises_and_omits_unmeasured_metrics() -> None:
    """The behaviour this whole module exists to provide: a real run against
    a cluster that answers nothing produces a *valid record* that is
    honestly empty, not an exception and not a record full of zeros."""
    runner = DryRunRunner(scripts={"k6 run": ScriptedResponse(stdout=json.dumps(K6_SUMMARY))})
    outcome = run_module.run_one(
        _planned(),
        system=_system(),
        scenario=_scenario(),
        runner=runner,
        dry_run=False,
        preflight_report_only=True,
        prometheus=_prometheus(),
    )
    record = outcome.record
    assert "synthetic" not in record["fidelity"]
    # k6 gave us these for real.
    assert record["metrics"]["throughput"] == pytest.approx(22.5)
    assert record["metrics"]["latency_p95"] == pytest.approx(44.0)
    # Nothing else was readable, so nothing else is present.
    for absent in ("cost_proxy", "cpu_seconds_per_event", "cpu_used", "generator_cpu_fraction"):
        assert absent not in record["metrics"], f"{absent} was never measured and must not appear"
        assert absent in record["fidelity"]["omitted_metrics"]
    assert not outcome.fidelity_report.valid
    assert record["fidelity"]["collection"]["unavailable"]
    assert record["fidelity"]["window"]["elapsed_seconds"] >= 0


def test_run_one_real_path_records_load_command_exit_codes() -> None:
    runner = DryRunRunner(
        scripts={"k6 run": ScriptedResponse(returncode=1, stdout="k6 blew up", stderr="x" * 3000 + "the reason")}
    )
    outcome = run_module.run_one(
        _planned(), system=_system(), scenario=_scenario(), runner=runner,
        dry_run=False, preflight_report_only=True, prometheus=_prometheus(),
    )
    assert 1 in outcome.record["fidelity"]["window"]["load_exit_codes"]
    tails = outcome.record["fidelity"]["window"]["load_stderr_tail"]
    assert any(t.endswith("the reason") and len(t) == 2000 for t in tails)
    assert "cross_check_stderr_tail" in outcome.record["fidelity"]["window"]


def test_real_run_launches_every_load_command_inside_the_generator_slice() -> None:
    """Without this the generator slice would be pinned and measured but
    empty: the generators would run anywhere, and their CPU would be
    reported as unavailable (zero delta) at best."""
    runner = DryRunRunner(scripts={"k6 run": ScriptedResponse(stdout=json.dumps(K6_SUMMARY))})
    run_module.run_one(
        _planned(), system=_system(), scenario=_scenario(), runner=runner,
        dry_run=False, preflight_report_only=True, prometheus=_prometheus(),
    )
    load_calls = [c["argv"] for c in runner.calls if "k6" in c["argv"] or "wrk2" in " ".join(c["argv"])]
    assert load_calls
    for argv in load_calls:
        assert argv[:6] == ["systemd-run", "--scope", "--quiet", "--collect", "--slice=generator.slice", "--"]


def test_rapl_bracket_reads_joules_as_root(monkeypatch: pytest.MonkeyPatch) -> None:
    # Regression (26/09/2026): _read_rapl_microjoules read a nonexistent
    # EnergyReading.value. Only root on a RAPL host reaches that line, so no
    # test or dry run had, and the first real rehearsal run crashed on it.
    config = live.CollectionConfig()
    monkeypatch.setattr(run_module, "_is_root", lambda: True)
    monkeypatch.setattr(run_module, "_real_read_text", {config.rapl_path: "123456789\n"}.get)
    assert run_module._read_rapl_microjoules(config) == pytest.approx(123456789.0)
    monkeypatch.setattr(run_module, "_is_root", lambda: False)
    assert run_module._read_rapl_microjoules(config) is None


def test_dry_run_load_commands_are_not_wrapped() -> None:
    runner = DryRunRunner()
    run_module.run_one(_planned(), system=_system(), scenario=_scenario(), runner=runner, dry_run=True)
    assert not any(c["argv"][:1] == ["systemd-run"] for c in runner.calls)


def test_dry_run_records_are_unchanged_by_the_live_path() -> None:
    """The synthetic path must keep producing a fully-populated record --
    the live path is additive, not a rewrite of dry-run behaviour."""
    # This fixture's emqtt-bench publisher has no lead-in mode, so the ODTE
    # lead-in is turned off here; the lead-in has its own tests below.
    outcome = run_module.run_one(
        _planned(), system=_system(), scenario=_scenario(), runner=DryRunRunner(), dry_run=True,
        lead_in_seconds=0,
    )
    assert outcome.record["fidelity"]["synthetic"] is True
    # Only the EAC's own metrics (ADR-0036) may be absent, and only because
    # this fixture's arm runs no EAC: absent, never 0.
    eac = ["eac_actions", "eac_actions_raw_edges", "eac_microservice_seconds", "eac_switches_to_microservice",
           "eac_switches_to_serverless"]
    expected = [] if _system().id.startswith("ours-") else eac
    assert outcome.record["fidelity"]["omitted_metrics"] == expected
    assert "lead_in" not in outcome.record["fidelity"]
    assert outcome.fidelity_report.valid


_SMART_CITY_QUEUE = {"tool": "smart-city-mqtt", "config": "experiments/scenarios/smart-city-cadence.json"}


def test_the_odte_lead_in_runs_before_the_measured_window() -> None:
    """Campaign 1 measured the collector's warm-up in every arm (04/10/2026).
    One collector window of steady publishing now precedes the window, and
    the scenario's own load starts only after it."""
    runner = DryRunRunner()
    outcome = run_module.run_one(
        _planned(), system=_system(), scenario=_scenario(generator={"queue": _SMART_CITY_QUEUE}),
        runner=runner, dry_run=True,
    )
    publisher_calls = [c["argv"] for c in runner.calls if "smart_city.py" in " ".join(c["argv"])]
    assert publisher_calls[0][-2:] == ["--lead-in", "300"]
    assert "--seed" in publisher_calls[0] and "--lead-in" not in publisher_calls[1]
    lead_in = outcome.record["fidelity"]["lead_in"]
    assert lead_in["applied"] is True and lead_in["requested_seconds"] == 300.0
    assert any(c.name == "odte_lead_in" and c.passed for c in outcome.fidelity_report.checks)


def test_a_lead_in_that_cannot_happen_invalidates_the_run() -> None:
    outcome = run_module.run_one(
        _planned(), system=_system(), scenario=_scenario(), runner=DryRunRunner(), dry_run=True,
    )
    assert not outcome.fidelity_report.valid
    assert "odte_lead_in: queue generator 'emqtt-bench' has no lead-in mode" in outcome.fidelity_report.reasons

    failing = DryRunRunner(scripts={"--lead-in": ScriptedResponse(returncode=1, stderr="workload publisher error")})
    outcome = run_module.run_one(
        _planned(), system=_system(), scenario=_scenario(generator={"queue": _SMART_CITY_QUEUE}),
        runner=failing, dry_run=True,
    )
    assert any("lead-in exited 1: workload publisher error" in r for r in outcome.fidelity_report.reasons)


class _ClockedPublisher:
    """A publisher that takes exactly as long as its ``--lead-in`` asks."""

    def __init__(self):
        self.now, self.calls = 0.0, []

    def run(self, argv, **kwargs):
        from harness.runner import CompletedCommand

        self.calls.append(list(argv))
        self.now += float(argv[argv.index("--lead-in") + 1])
        return CompletedCommand(0, "", "", 0.0)


def _lead_in(publisher, settle, *, max_seconds=900.0):
    return run_module._run_lead_in(
        _scenario(generator={"queue": _SMART_CITY_QUEUE}), seconds=120, runner=publisher, arrival_seed=7,
        mqtt_target=None, wrap=lambda c: c, clock_fn=lambda: publisher.now,
        settle=settle, settle_max_seconds=max_seconds,
    )


def test_a_settling_lead_in_publishes_until_desired_replicas_hold() -> None:
    # Deviation 4 (25/10/2026): a scale-up at the lead-in's start was held by
    # Knative's 5 m scale-down-delay into the quiescence window.
    publisher = _ClockedPublisher()
    lead_in = _lead_in(publisher, lambda now: (now >= 300, f"checked at {now:g}"))
    assert [c[-1] for c in publisher.calls] == ["120", "60", "60", "60"]
    assert lead_in["applied"] and lead_in["elapsed_seconds"] == 300
    assert lead_in["settle"] == {"settled": True, "detail": "checked at 300", "checks": 4, "max_seconds": 900.0}


def test_a_lead_in_that_never_settles_stops_at_its_cap_and_says_so() -> None:
    publisher = _ClockedPublisher()
    lead_in = _lead_in(publisher, lambda now: (False, "still moving"), max_seconds=300)
    assert lead_in["elapsed_seconds"] == 300 and lead_in["applied"]
    assert lead_in["settle"]["settled"] is False and lead_in["settle"]["detail"] == "still moving"


def test_an_already_settled_lead_in_is_not_extended() -> None:
    publisher = _ClockedPublisher()
    lead_in = _lead_in(publisher, lambda now: (True, "held"))
    assert len(publisher.calls) == 1 and lead_in["elapsed_seconds"] == 120


def test_the_queues_drain_under_the_previous_arm_before_the_switch() -> None:
    # Deviation 4 (25/10/2026): switching first let the next arm's serverless
    # form take under-provisioned's backlog, and the gate then saw nothing.
    from harness.runner import CompletedCommand

    class Recorder:
        def __init__(self):
            self.calls = []

        def run(self, argv, **kwargs):
            self.calls.append("drain" if "list_queues" in argv else "apply" if argv[0] == "bash" else "other")
            return CompletedCommand(0, "", "", 0.0)

    recorder = Recorder()
    gate = run_module._drain_then_apply_arm(_system(), recorder, "ktwin", timeout_seconds=60)
    assert recorder.calls == ["drain", "apply"]
    assert gate["initial_backlog"] == {}


def test_a_zero_lead_in_reproduces_campaign_one() -> None:
    runner = DryRunRunner()
    outcome = run_module.run_one(
        _planned(), system=_system(), scenario=_scenario(generator={"queue": _SMART_CITY_QUEUE}),
        runner=runner, dry_run=True, lead_in_seconds=0,
    )
    assert not any("--lead-in" in c["argv"] for c in runner.calls)
    assert "lead_in" not in outcome.record["fidelity"]


# --------------------------------------------------------------------------- #
# Load commands
# --------------------------------------------------------------------------- #


def test_k6_command_passes_the_scenarios_own_rates_not_the_scripts_defaults() -> None:
    commands = run_module.build_load_commands(_scenario(), target_url="http://sut.test")
    k6 = next(c for c in commands if c[0] == "k6")
    joined = " ".join(k6)
    assert "START_RATE_HZ=5.0" in joined
    assert "END_RATE_HZ=40.0" in joined
    assert "TARGET_URL=http://sut.test" in joined
    assert "DURATION_SECONDS=900" in joined
    assert "--summary-export" not in joined, "--summary-export writes a file; handleSummary goes to stdout"


def test_wrk2_cross_check_is_invoked_with_the_arguments_it_requires() -> None:
    """Regression: the cross-check used to be invoked with no arguments at
    all, and wrk2's invoke.sh exits 1 without three of them."""
    commands = run_module.build_load_commands(_scenario(), target_url="http://sut.test")
    wrk2 = next(c for c in commands if c[0] == "bash" and "wrk2" in c[1])
    assert wrk2[2:] == ["http://sut.test", "900", "22"]


def test_burst_scenario_passes_burst_parameters() -> None:
    scenario = _scenario(
        arrival_rate_profile={
            "type": "burst", "baseline_rate_hz": 20.0, "burst_rate_hz": 160.0,
            "burst_duration_seconds": 30, "burst_count": 4, "shape": "step",
        }
    )
    joined = " ".join(run_module.build_load_commands(scenario)[0])
    assert "BASELINE_RATE_HZ=20.0" in joined
    assert "BURST_RATE_HZ=160.0" in joined
    assert "BURST_COUNT=4" in joined


# --------------------------------------------------------------------------- #
# Regressions from the first real campaign run (12/09/2026)
# --------------------------------------------------------------------------- #


def test_a_sub_second_window_still_renders_a_valid_promql_range() -> None:
    """PromQL's smallest valid range is 1s; `[0s]` is a parse error, not an
    empty result.

    Found on the first real run: the load commands exited immediately (no k6
    binary), so the window was milliseconds wide and every `increase()`
    query came back HTTP 400 -- reported as unavailable, but blaming the
    query rather than the window.
    """
    config = live.CollectionConfig()
    assert config.render("events_total", window_seconds=0.03).endswith("[1s]))")
    assert config.render("events_total", window_seconds=0.0).endswith("[1s]))")
    assert config.render("events_total", window_seconds=900.0).endswith("[900s]))")


def test_a_degenerate_window_is_recorded_as_such() -> None:
    data = live.collect_live_run_data(
        scenario=_scenario(),
        config=live.CollectionConfig(),
        http=_prometheus(),
        read_text=lambda path: None,
        load_stdout=[""],
        window_start=1000.0,
        window_end=1000.02,
        throttle_count_before=None,
        throttle_count_after=None,
        cpu_before={},
        cpu_after={},
    )
    degenerate = data.scalars["degenerate_window"]
    assert degenerate.source == "harness"
    assert "did not run for the scenario" in degenerate.detail
    # It is provenance, not a metric: it must not reach the run record's
    # `metrics` object, which is reserved for measurements of the system.
    assert "degenerate_window" not in run_module.run_one(
        _planned(), system=_system(), scenario=_scenario(), runner=DryRunRunner(),
        dry_run=False, preflight_report_only=True, prometheus=_prometheus(),
    ).record["metrics"]


def test_a_full_length_window_records_no_degeneracy_note() -> None:
    data = live.collect_live_run_data(
        scenario=_scenario(),
        config=live.CollectionConfig(),
        http=_prometheus(),
        read_text=lambda path: None,
        load_stdout=[""],
        window_start=1000.0,
        window_end=1900.0,
        throttle_count_before=None,
        throttle_count_after=None,
        cpu_before={},
        cpu_after={},
    )
    assert "degenerate_window" not in data.scalars


def test_queue_depth_query_uses_the_per_object_rabbitmq_family() -> None:
    """The aggregated /metrics endpoint's `rabbitmq_queue_messages_ready` has
    no vhost or queue label at all; only `/metrics/detailed`'s per-object
    families do. Selecting `vhost="/"` on the aggregated series matched
    nothing on a cluster that was in fact exporting queue depth."""
    rendered = live.CollectionConfig().render("queue_depth", window_seconds=900)
    assert "rabbitmq_detailed_queue_messages_ready" in rendered
    assert 'vhost="/"' in rendered


# --------------------------------------------------------------------------- #
# The pre-registered metrics (implemented 12/09/2026)
# --------------------------------------------------------------------------- #


def _odte_matrix(series: list[tuple[str, list[float]]]) -> dict:
    return {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [
                {
                    "metric": {"twin_interface": iface, "direction": "pt_to_dt"},
                    "values": [[float(i), str(v)] for i, v in enumerate(values)],
                }
                for iface, values in series
            ],
        },
    }


def _odte_prometheus(series):
    payload = _odte_matrix(series)

    def handler(req):
        query = unquote_plus(req[1])
        body = payload if "ktwin_odte" in query else _empty_matrix()
        return 200, {"content-type": "application/json"}, json.dumps(body).encode()

    return HttpClient(base_url="http://p.test:9090", transport=FakeTransport(routes={"GET /api/v1/query_range": handler}))


def test_each_interface_is_compared_against_its_own_odte_target() -> None:
    """ADR-0005 Decision 4: a 30-second sensor must stay fresher than a
    120-second one, so a single shared threshold would be the exact error the
    per-twin target exists to prevent. Here `fast` sits above its own 0.95
    target for half its samples and `slow` above its 0.80 target for all of
    them -- a shared threshold would score them identically."""
    http = _odte_prometheus([
        ("fast", [0.99, 0.99, 0.90, 0.90]),   # 2/4 >= 0.95
        ("slow", [0.85, 0.85, 0.85, 0.85]),   # 4/4 >= 0.80
    ])
    config = live.CollectionConfig(odte_targets={"fast": 0.95, "slow": 0.80})
    mean, weakest = live.odte_above_target(http, config, start=0.0, end=100.0, window_seconds=100.0)
    assert mean.value == pytest.approx((0.5 + 1.0) / 2)
    assert weakest.value == pytest.approx(0.5)
    assert "fast" in weakest.detail


def test_odte_fraction_is_a_mean_of_interfaces_not_a_pooled_sample_count() -> None:
    """Pooling would let one chatty interface dominate: a platform keeping a
    single high-frequency twin healthy while failing several quiet ones would
    score well. Here `chatty` has eight good samples and `quiet` two bad ones
    -- pooled that is 0.8, per-interface it is 0.5."""
    http = _odte_prometheus([
        ("chatty", [0.99] * 8),
        ("quiet", [0.10, 0.10]),
    ])
    config = live.CollectionConfig(odte_targets={"chatty": 0.95, "quiet": 0.95})
    mean, _ = live.odte_above_target(http, config, start=0.0, end=100.0, window_seconds=100.0)
    assert mean.value == pytest.approx(0.5)


def test_an_interface_with_no_samples_contributes_nothing_rather_than_a_zero() -> None:
    """A twin that emitted no events did not spend the window below target;
    it was not observed. ADR-0016's rule applies within a metric too."""
    http = _odte_prometheus([("seen", [0.99, 0.99])])
    config = live.CollectionConfig(odte_targets={"seen": 0.95, "silent": 0.95})
    mean, _ = live.odte_above_target(http, config, start=0.0, end=100.0, window_seconds=100.0)
    assert mean.value == pytest.approx(1.0), "the silent interface must not drag the mean to 0.5"
    assert "['seen']" in mean.detail


def test_an_interface_emitting_odte_with_no_configured_target_is_reported_loudly() -> None:
    http = _odte_prometheus([("known", [0.99]), ("unconfigured", [0.99])])
    config = live.CollectionConfig(odte_targets={"known": 0.95})
    mean, _ = live.odte_above_target(http, config, start=0.0, end=100.0, window_seconds=100.0)
    assert "IGNORED ['unconfigured']" in mean.detail


def test_odte_fraction_is_unavailable_without_targets_or_data() -> None:
    no_targets = live.odte_above_target(
        _odte_prometheus([("a", [0.9])]), live.CollectionConfig(),
        start=0.0, end=1.0, window_seconds=1.0,
    )[0]
    assert not no_targets.available and "no per-twin ODTE targets" in no_targets.detail

    no_data = live.odte_above_target(
        _prometheus(), live.CollectionConfig(odte_targets={"a": 0.95}),
        start=0.0, end=1.0, window_seconds=1.0,
    )[0]
    assert not no_data.available


def test_manual_tuning_actions_counts_hand_chosen_replica_decisions() -> None:
    """H3's claim is that `auto` mode removes per-twin scaling decisions. A
    fixed-replica arm scores one per interface; ours-rule scores zero."""
    pinned = "spec:\n  service:\n    autoScaling:\n      minScale: 8\n---\nspec:\n  service:\n    autoScaling:\n      minScale: 8\n"
    measurement = live.manual_tuning_actions({"/o.yaml": pinned}.get, overlay_patch_path="/o.yaml")
    assert measurement.value == 2.0
    assert measurement.source == "overlay"

    unpinned = live.manual_tuning_actions(
        {"/o.yaml": "spec:\n  executionMode: serverless\n"}.get, overlay_patch_path="/o.yaml"
    )
    assert unpinned.value == 0.0


def test_manual_tuning_actions_is_unavailable_when_no_overlay_is_named() -> None:
    assert not live.manual_tuning_actions(lambda p: None, overlay_patch_path=None).available


def test_manual_interventions_distinguishes_no_log_from_no_channel() -> None:
    """Zero with a configured log is a real observation: the harness drove the
    run, took no action, and provided the channel a human would have used.
    Zero with NO channel configured would be a fabricated zero, so it is
    unavailable instead."""
    none_recorded = live.manual_interventions(lambda p: None, log_path="/run.interventions")
    assert none_recorded.value == 0.0
    assert none_recorded.source == "harness"

    no_channel = live.manual_interventions(lambda p: None, log_path=None)
    assert not no_channel.available
    assert "absence of evidence is not evidence of absence" in no_channel.detail

    recorded = live.manual_interventions(
        {"/run.interventions": "# comments ignored\nrestarted the dispatcher\nbumped replicas\n"}.get,
        log_path="/run.interventions",
    )
    assert recorded.value == 2.0


def test_joules_per_event_uses_the_counter_delta_not_a_single_reading() -> None:
    """RAPL's counter is cumulative, so one reading is the machine's lifetime
    energy rather than the run's."""
    measurement = live.joules_per_event(
        microjoules_before=1_000_000.0, microjoules_after=3_000_000.0, events_processed=1000.0
    )
    assert measurement.value == pytest.approx(0.002)
    assert "WHOLE-HOST package energy" in measurement.detail


def test_joules_per_event_reports_a_wrapped_counter_when_its_width_is_unknown() -> None:
    wrapped = live.joules_per_event(
        microjoules_before=9_000_000.0, microjoules_after=1_000.0, events_processed=100.0
    )
    assert not wrapped.available
    assert "wrapped during the run" in wrapped.detail


def test_joules_per_event_corrects_one_wrap_by_the_kernels_own_range() -> None:
    # The measurement machine's range (28/09/2026): 262,143 J. Before the
    # wrap 5 J short of it, after the wrap at 15 J: 20 J over the window.
    rng = 262_143_328_850.0
    wrapped = live.joules_per_event(
        microjoules_before=rng - 5_000_000.0, microjoules_after=15_000_000.0,
        events_processed=1000.0, range_microjoules=rng,
    )
    assert wrapped.value == pytest.approx(0.02)
    assert "wrapped once" in wrapped.detail


def test_joules_per_event_is_unavailable_without_rapl() -> None:
    assert not live.joules_per_event(
        microjoules_before=None, microjoules_after=None, events_processed=100.0
    ).available


def test_cold_start_counts_only_pods_created_during_the_run() -> None:
    """The window filter is what makes this a COLD-start figure rather than a
    pod-age figure: a pod already running when the run began was warm, and
    counting it would understate exactly the cost H3 is about."""
    pods = {
        "items": [
            {   # a SERVERLESS twin: a Knative revision pod, which carries
                # serving.knative.dev/service and NOT ktwin/twin-interface
                "metadata": {
                    "creationTimestamp": "2026-09-12T00:00:10Z",
                    "labels": {"serving.knative.dev/service": "airq"},
                },
                "status": {"conditions": [
                    {"type": "Ready", "status": "True", "lastTransitionTime": "2026-09-12T00:00:14Z"}
                ]},
            },
            {   # created long before the window -- already warm, must be ignored
                "metadata": {
                    "creationTimestamp": "2026-09-11T00:00:00Z",
                    "labels": {"ktwin/twin-interface": "airq"},
                },
                "status": {"conditions": [
                    {"type": "Ready", "status": "True", "lastTransitionTime": "2026-09-11T00:05:00Z"}
                ]},
            },
        ]
    }
    runner = DryRunRunner(scripts={"kubectl get pods": ScriptedResponse(stdout=json.dumps(pods))})
    start = 1789171200.0  # 2026-09-12T00:00:00Z
    measurement = live.cold_start_to_serving(
        runner, namespace="ktwin", window_start=start, window_end=start + 60,
        interfaces=("airq",),
    )
    assert measurement.value == pytest.approx(4.0)
    assert "1 pod(s)" in measurement.detail


def test_no_cold_start_during_the_run_is_unavailable_not_zero() -> None:
    runner = DryRunRunner(scripts={"kubectl get pods": ScriptedResponse(stdout=json.dumps({"items": []}))})
    measurement = live.cold_start_to_serving(
        runner, namespace="ktwin", window_start=0.0, window_end=60.0, interfaces=("airq",)
    )
    assert not measurement.available
    assert "nothing cold-started" in measurement.detail


def test_a_serverless_twin_pod_is_found_by_its_knative_label() -> None:
    """FOUND LIVE 12/09/2026: selecting on ktwin/twin-interface matched zero
    pods in the whole namespace, because that label belongs to the
    MICROSERVICE form's pod template while a serverless twin runs as a
    Knative revision labelled serving.knative.dev/service. Serverless is the
    default mode and most of the campaign, so the metric would have been
    permanently and silently unavailable -- and "no cold start occurred" is a
    perfectly plausible reading of that."""
    start = 1789171200.0
    pods = {"items": [
        {
            "metadata": {
                "creationTimestamp": "2026-09-12T00:00:05Z",
                "labels": {"serving.knative.dev/service": "parkingspot"},
            },
            "status": {"conditions": [
                {"type": "Ready", "status": "True", "lastTransitionTime": "2026-09-12T00:00:08Z"}
            ]},
        },
        {   # a platform pod that is NOT a twin service under test
            "metadata": {
                "creationTimestamp": "2026-09-12T00:00:05Z",
                "labels": {"serving.knative.dev/service": "event-store"},
            },
            "status": {"conditions": [
                {"type": "Ready", "status": "True", "lastTransitionTime": "2026-09-12T00:01:05Z"}
            ]},
        },
    ]}
    runner = DryRunRunner(scripts={"kubectl get pods": ScriptedResponse(stdout=json.dumps(pods))})
    measurement = live.cold_start_to_serving(
        runner, namespace="ktwin", window_start=start, window_end=start + 60,
        interfaces=("parkingspot",),
    )
    assert measurement.value == pytest.approx(3.0), "the event-store pod must not be counted"
    assert "['parkingspot']" in measurement.detail


def test_cold_start_without_an_interface_list_refuses_rather_than_guessing() -> None:
    runner = DryRunRunner(scripts={"kubectl get pods": ScriptedResponse(stdout='{"items": []}')})
    measurement = live.cold_start_to_serving(
        runner, namespace="ktwin", window_start=0.0, window_end=60.0
    )
    assert not measurement.available
    assert "no twin interfaces named" in measurement.detail


# --------------------------------------------------------------------------- #
# H2: reaction time (ADR-0018)
# --------------------------------------------------------------------------- #


def _pod_count_prometheus(points: list[tuple[float, float]]) -> HttpClient:
    def handler(request):
        _method, url, _headers, _body = request
        query = unquote_plus(url)
        body = _matrix("", points) if "container_memory_working_set_bytes" in query else _empty_matrix()
        return 200, {"content-type": "application/json"}, json.dumps(body).encode()

    return HttpClient(base_url="http://p.test:9090", transport=FakeTransport(routes={"GET /api/v1/query_range": handler}))


def test_reaction_time_is_the_first_change_in_workload_pod_count() -> None:
    """Any change counts, in either direction: a burst is answered by scaling
    out and a device drop-out by scaling in, and both are the platform
    reacting to the injection."""
    onset = 1000.0
    http = _pod_count_prometheus(
        [(985.0, 3.0), (1000.0, 3.0), (1015.0, 3.0), (1030.0, 5.0), (1045.0, 5.0)]
    )
    measurement = live.reaction_time(
        http, live.CollectionConfig(step="15s"),
        onset_epoch_seconds=onset, window_end=1900.0, window_seconds=900.0,
        interfaces=("airq", "streetlight"),
    )
    assert measurement.value == pytest.approx(30.0)
    assert "3 -> 5" in measurement.detail
    assert "15s scrape interval" in measurement.detail


def test_reaction_time_counts_a_scale_in_as_a_reaction() -> None:
    http = _pod_count_prometheus([(985.0, 6.0), (1000.0, 6.0), (1015.0, 4.0)])
    measurement = live.reaction_time(
        http, live.CollectionConfig(step="15s"),
        onset_epoch_seconds=1000.0, window_end=1900.0, window_seconds=900.0,
        interfaces=("airq",),
    )
    assert measurement.value == pytest.approx(15.0)


def test_no_reaction_is_unavailable_rather_than_the_window_length() -> None:
    """ADR-0018: recording `window_end - onset` would present a censored
    observation as a measurement, and it would be the largest value in every
    sample -- systematically flattering whichever arm reacted least."""
    http = _pod_count_prometheus([(1000.0, 3.0), (1015.0, 3.0), (1030.0, 3.0)])
    measurement = live.reaction_time(
        http, live.CollectionConfig(step="15s"),
        onset_epoch_seconds=1000.0, window_end=1900.0, window_seconds=900.0,
        interfaces=("airq",),
    )
    assert not measurement.available
    assert "never moved from 3" in measurement.detail
    assert "900s" in measurement.detail


def test_reaction_time_needs_a_baseline_from_at_or_before_the_onset() -> None:
    """Without a pre-injection sample there is nothing for the first
    post-injection sample to be a change FROM, so the first sample after the
    onset must not be mistaken for one."""
    http = _pod_count_prometheus([(1020.0, 3.0), (1035.0, 9.0)])
    measurement = live.reaction_time(
        http, live.CollectionConfig(step="15s"),
        onset_epoch_seconds=1000.0, window_end=1900.0, window_seconds=900.0,
        interfaces=("airq",),
    )
    assert not measurement.available
    assert "no workload pod-count sample at or before" in measurement.detail


def test_reaction_time_without_a_stimulus_carries_the_reason_it_was_given() -> None:
    """The reason comes from `inject.resolve_stimulus`, which knows whether
    this scenario injects nothing, steps nothing, or had an injection that
    failed -- three different states that must not read alike."""
    measurement = live.reaction_time(
        _prometheus(), live.CollectionConfig(),
        onset_epoch_seconds=None, window_end=1900.0, window_seconds=900.0,
        interfaces=("airq",),
        stimulus_detail="scenario 'x' neither injects a degradation nor steps its arrival rate",
    )
    assert not measurement.available
    assert "neither injects a degradation" in measurement.detail


def test_reaction_time_query_excludes_the_permanent_dispatcher_pods() -> None:
    """Found live 13/09/2026: the naive `pod=~"<interface>-.*"` also matches
    each interface's own permanent `-dispatcher-` Deployment, which was 6 of
    the 8 matching pods -- so a dispatcher restart would read as a reaction."""
    rendered = live.CollectionConfig().render(
        "workload_pod_count", window_seconds=900.0, interfaces=("airq", "streetlight")
    )
    assert 'pod=~"(airq|streetlight)-.*"' in rendered
    assert 'pod!~".*-dispatcher-.*"' in rendered


def test_reaction_time_reaches_the_run_record_through_collect_live_run_data() -> None:
    onset = 1200.0
    http = _pod_count_prometheus([(1185.0, 2.0), (1200.0, 2.0), (1215.0, 7.0)])
    data = live.collect_live_run_data(
        scenario=_scenario(kind="degradation"),
        config=live.CollectionConfig(odte_targets={"airq": 0.95}),
        http=http,
        read_text=lambda path: None,
        load_stdout=[""],
        window_start=1000.0,
        window_end=1900.0,
        throttle_count_before=None,
        throttle_count_after=None,
        cpu_before={},
        cpu_after={},
        stimulus_onset_epoch=onset,
    )
    assert data.scalars["reaction_time"].value == pytest.approx(15.0)


def test_two_publisher_shards_have_their_drop_counters_summed_not_picked() -> None:
    """A device-dropout run publishes from two concurrent shards. Taking the
    first parseable summary would under-report the run's drops by exactly the
    other shard's share."""
    data = live.collect_live_run_data(
        scenario=_scenario(generator={"queue": {"tool": "emqtt-bench", "config": "c.json"}}),
        config=live.CollectionConfig(),
        http=_prometheus(),
        read_text=lambda path: None,
        load_stdout=[
            "pub_succ(total): 700\npub_fail(total): 3\n",
            "pub_succ(total): 200\npub_fail(total): 5\n",
        ],
        window_start=1000.0,
        window_end=1900.0,
        throttle_count_before=None,
        throttle_count_after=None,
        cpu_before={},
        cpu_after={},
    )
    assert data.scalars["dropped_iterations"].value == pytest.approx(8.0)
    assert "pub_succ=900" in data.scalars["dropped_iterations"].detail


def test_a_shard_with_unreadable_counters_voids_the_total_rather_than_understating_it() -> None:
    """invoke.sh deliberately declines to print a total when one of its own
    segments could not be read; summing only the shards that did report would
    quietly understate the run."""
    summary = live._sum_emqtt_summaries(["pub_succ(total): 700\npub_fail(total): 3\n", "pub_succ(total): 200\n"])
    assert summary is not None
    assert summary.published is None


def test_queue_only_scenario_falls_back_to_the_observed_rate_without_publisher_counters() -> None:
    scenario = _scenario(generator={"http": None, "queue": {"tool": "emqtt-bench", "config": "x.json"}})

    def _answer_event_rate_only(req):
        query = unquote_plus(req[1])
        payload = (
            _matrix("event_rate", [(1.0, 15.0), (2.0, 15.0), (3.0, 15.0)])
            if "rate(ktwin_observation_seconds_count" in query and "increase(" not in query
            else _empty_matrix()
        )
        return 200, {"content-type": "application/json"}, json.dumps(payload).encode()

    data = live.collect_live_run_data(
        scenario=scenario, config=live.CollectionConfig(),
        http=_prometheus({"GET /api/v1/query_range": _answer_event_rate_only}),
        read_text=lambda path: None, load_stdout=["publisher crashed before printing counters"],
        window_start=1000.0, window_end=1900.0,
        throttle_count_before=None, throttle_count_after=None, cpu_before={}, cpu_after={},
    )
    achieved = data.scalars["achieved_rate_hz"]
    assert achieved.source == "prometheus"
    assert achieved.value == pytest.approx(15.0)
    # And the run still cannot pass: without publisher counters there is no
    # drop count, so the drop monitor fails on "not measured".
    assert not data.scalars["dropped_iterations"].available


def test_depth_monitor_bounds_the_ingress_queue_not_the_suts_backlog() -> None:
    """Regression (26/09/2026, ADR-0023): the monitor summed every queue, so
    a rehearsal run was invalidated by 8961 messages backed up in the SUT's
    own off-street-parking queue while the ingress queue stayed empty."""
    def _answer(req):
        query = unquote_plus(req[1])
        if 'queue="mqtt-dispatcher-queue"' in query:
            payload = _matrix("ingress", [(1.0, 0.0), (2.0, 3.0), (3.0, 0.0)])
        elif "rabbitmq_detailed_queue_messages_ready" in query:
            payload = _matrix("all", [(1.0, 10.0), (2.0, 9000.0), (3.0, 8961.0)])
        else:
            payload = _empty_matrix()
        return 200, {"content-type": "application/json"}, json.dumps(payload).encode()

    runner = DryRunRunner(scripts={"k6 run": ScriptedResponse(stdout=json.dumps(K6_SUMMARY))})
    outcome = run_module.run_one(
        _planned(), system=_system(), scenario=_scenario(), runner=runner,
        dry_run=False, preflight_report_only=True,
        prometheus=_prometheus({"GET /api/v1/query_range": _answer}),
    )
    depth = next(c for c in outcome.fidelity_report.checks if c.name == "queue_depth_bounds")
    assert depth.passed, depth.detail
    assert "ingress" in depth.detail
    # The SUT's backlog is still recorded, as data.
    assert max(outcome.record["metrics"]["queue_depth_samples"]) == 9000.0
    assert max(outcome.record["metrics"]["ingress_queue_depth_samples"]) == 3.0


def test_depth_monitor_still_fails_on_an_ingress_backlog() -> None:
    def _answer(req):
        query = unquote_plus(req[1])
        payload = (
            _matrix("ingress", [(1.0, 0.0), (2.0, 5000.0)])
            if 'queue="mqtt-dispatcher-queue"' in query else _empty_matrix()
        )
        return 200, {"content-type": "application/json"}, json.dumps(payload).encode()

    runner = DryRunRunner(scripts={"k6 run": ScriptedResponse(stdout=json.dumps(K6_SUMMARY))})
    outcome = run_module.run_one(
        _planned(), system=_system(), scenario=_scenario(), runner=runner,
        dry_run=False, preflight_report_only=True,
        prometheus=_prometheus({"GET /api/v1/query_range": _answer}),
    )
    depth = next(c for c in outcome.fidelity_report.checks if c.name == "queue_depth_bounds")
    assert not depth.passed


def test_real_run_records_host_boot_context_and_outage_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    # With scheduled power cuts and automatic recovery, the analysis needs to
    # know which boot each run ran in (descriptive, not an exclusion rule).
    files = {"/proc/sys/kernel/random/boot_id": "abc-123\n", "/proc/uptime": "4242.17 9000.00\n"}
    monkeypatch.setattr(run_module, "_real_read_text", lambda path: files.get(path))
    runner = DryRunRunner(scripts={"k6 run": ScriptedResponse(stdout=json.dumps(K6_SUMMARY))})
    pause = {"paused_seconds": 600.0, "waited_for_outages": ["27/09/2026 14:00-16:00 +0330"]}
    outcome = run_module.run_one(
        _planned(), system=_system(), scenario=_scenario(), runner=runner,
        dry_run=False, preflight_report_only=True, prometheus=_prometheus(), pre_run_outage_pause=pause,
    )
    assert outcome.record["fidelity"]["host"] == {"boot_id": "abc-123", "uptime_seconds": 4242.17}
    assert outcome.record["fidelity"]["pre_run_outage_pause"] == pause


def test_dry_run_records_carry_no_host_context() -> None:
    outcome = run_module.run_one(_planned(), system=_system(), scenario=_scenario(), runner=DryRunRunner(), dry_run=True)
    assert "host" not in outcome.record["fidelity"]


def test_odte_instance_series_are_kept_per_instance_and_say_why_when_missing() -> None:
    """Campaign 1 kept no ODTE series, so its ODTE could not be recomputed
    once Prometheus's 6 h retention passed (04/10/2026)."""
    odte = {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"twin_interface": "streetlight", "twin_instance": "streetlight-001", "direction": "pt_to_dt"},
         "values": [[100, "0.2"], [115, "NaN"]]},
        {"metric": {"twin_interface": "streetlight", "twin_instance": "streetlight-010", "direction": "pt_to_dt"},
         "values": [[100, "1"]]},
    ]}}
    http = _prometheus({"GET query=ktwin_odte": odte, "GET query=ktwin_reliability": (500, b"boom")})
    out = live.odte_instance_series(http, live.CollectionConfig(), start=100.0, end=200.0)
    series = out["metrics"]["ktwin_odte"]
    assert series["streetlight/streetlight-001/pt_to_dt"] == [[100.0, 0.2], [115.0, None]]
    assert series["streetlight/streetlight-010/pt_to_dt"] == [[100.0, 1.0]]
    assert out["metrics"]["ktwin_timeliness"] == {}
    assert "Prometheus query failed" in out["metrics"]["ktwin_reliability"]["error"]


def test_load_only_profile_compares_the_load_interfaces_own_publishes() -> None:
    """Campaign 2: the profile is the parking spot's own rate with the device
    cadence on top, so the arrival-rate monitor must count that interface's
    publishes alone (24/10/2026: counting every publish put each run several
    percent over a 1% tolerance)."""
    profile = {"type": "burst_ramp", "rate_is_load_only": True, "base_rate_hz": 5.0, "ramp_seconds": 60,
               "ramp_to_hz": 25.0, "hold_seconds": 90, "hold_rate_hz": 50.0, "cycles": 2,
               "first_onset_seconds": 100, "spacing_seconds": 300}
    scenario = _scenario(
        duration_seconds=900.0, arrival_rate_profile=profile,
        generator={"http": None, "queue": {"tool": "smart-city-mqtt", "config": "x.json",
                                           "load_interface": "ngsi-ld-city-parkingspot"}},
    )
    intended = live.intended_rate_hz(profile, duration_seconds=900)
    parking = round(intended.value * 900)
    stdout = (f"PUBLISHED ngsi-ld-city-device 90\nPUBLISHED ngsi-ld-city-parkingspot {parking}\n"
              f"PUBLISHED ngsi-ld-city-streetlight 900\npub_succ(total): {parking + 990}\npub_fail(total): 0\n")
    data = live.collect_live_run_data(
        scenario=scenario, config=live.CollectionConfig(), http=_prometheus(),
        read_text=lambda path: None, load_stdout=[stdout],
        window_start=1000.0, window_end=1900.0,
        throttle_count_before=None, throttle_count_after=None, cpu_before={}, cpu_after={},
    )
    achieved = data.scalars["achieved_rate_hz"]
    assert achieved.source == "mqtt-publisher" and "ngsi-ld-city-parkingspot" in achieved.detail
    assert achieved.value == pytest.approx(parking / 900)
    assert data.scalars["intended_rate_hz"].value == pytest.approx(intended.value)
    report = evaluate_fidelity(
        intended_rate_hz=data.scalars["intended_rate_hz"].value, achieved_rate_hz=achieved.value,
        dropped_iterations=0, queue_depth_samples=[0] * 30, max_queue_depth=100,
        generator_cpu_fraction=0.1, sut_cpu_fraction=0.4, throttle_event_count=0,
        steady_state_series=[20] * 30,
    )
    assert next(c for c in report.checks if c.name == "achieved_vs_intended_arrival_rate").passed


def test_load_only_profile_without_a_published_line_is_not_measured() -> None:
    profile = {"type": "ramp", "rate_is_load_only": True, "start_rate_hz": 5.0, "end_rate_hz": 5.0}
    scenario = _scenario(
        arrival_rate_profile=profile,
        generator={"http": None, "queue": {"tool": "smart-city-mqtt", "config": "x.json"}},
    )
    data = live.collect_live_run_data(
        scenario=scenario, config=live.CollectionConfig(), http=_prometheus(),
        read_text=lambda path: None, load_stdout=["pub_succ(total): 4500\npub_fail(total): 0\n"],
        window_start=1000.0, window_end=1900.0,
        throttle_count_before=None, throttle_count_after=None, cpu_before={}, cpu_after={},
    )
    assert not data.scalars["queue_achieved_rate_hz"].available
    assert data.scalars["achieved_rate_hz"].source != "mqtt-publisher"
