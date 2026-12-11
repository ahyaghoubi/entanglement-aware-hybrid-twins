"""Unit and end-to-end tests for the ODTE Collector.

These lock the ADR-0005 semantics: Eq. (2)/(7) observation maths, Eq. (4)/(8)
timeliness as an empirical CDF (not a normalised age ratio), Eq. (5)/(9)
reliability, Eq. (6)/(10)/(11) availability (A = 1 by definition for
PT->DT), Eq. (12)'s per-direction reporting, sliding-window pruning, and the
HTTP sink end to end. See test_odte_validation.py for the RQ1 accuracy
harness itself.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

import pytest

from ktwin_common.cloudevents import CloudEvent, to_http
from ktwin_common.httpsrv import serve
from ktwin_common.promtext import Registry
from ktwin_common.timeutil import FixedClock, SystemClock

from odte_collector.aggregate import aggregate_values, group_instances_by_interface, group_interfaces_by_system
from odte_collector.config import CollectorConfig, ConfigError, TwinInterfaceConfig, load_from_json
from odte_collector.observation import (
    compute_dt_to_pt_observation,
    compute_exec_seconds,
    compute_pt_to_dt_observation,
)
from odte_collector.server import Collector, build_routes
from odte_collector.windows import DT_TO_PT, PT_TO_DT, SeriesKey

# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def make_collector(
    *,
    td: float = 0.2,
    period: float = 1.0,
    window_seconds: float = 10.0,
    enable_dt_to_pt: bool = False,
    action_td: float | None = None,
    expected_heartbeats: float | None = None,
    extra_buckets: tuple[float, ...] = (),
) -> tuple[Collector, FixedClock, CollectorConfig]:
    clock = FixedClock(0.0)
    iface = TwinInterfaceConfig(
        name="airq",
        desired_timeliness_td=td,
        nominal_update_period=period,
        enable_dt_to_pt=enable_dt_to_pt,
        action_desired_timeliness_td=action_td,
        expected_heartbeats_per_second=expected_heartbeats,
    )
    bucket_set = {0.05, 0.1, td, 0.5, 1.0, *extra_buckets}
    if enable_dt_to_pt:
        bucket_set.add(iface.action_td)
    config = CollectorConfig(
        window_seconds=window_seconds,
        interfaces={"airq": iface},
        histogram_buckets=tuple(sorted(bucket_set)),
    )
    collector = Collector(config, clock=clock, registry=Registry())
    return collector, clock, config


def make_event(
    *,
    instance: str = "airq-1",
    producer_time: float | None,
    interface: str = "airq",
    exec_ms: float | None = None,
    extra_ext: dict[str, str] | None = None,
    event_id: str = "evt-1",
) -> CloudEvent:
    extensions: dict[str, str] = {}
    if exec_ms is not None:
        extensions["execmillis"] = str(exec_ms)
    if extra_ext:
        extensions.update(extra_ext)
    return CloudEvent(
        id=event_id,
        source=instance,
        type=f"ktwin.real.{interface}",
        time=producer_time,
        extensions=extensions,
    )


# --------------------------------------------------------------------------- #
# observation.py — Eq. (2)/(7) maths
# --------------------------------------------------------------------------- #


def test_compute_exec_seconds_default_and_conversion() -> None:
    assert compute_exec_seconds(None) == 0.0
    assert compute_exec_seconds(12.5) == pytest.approx(0.0125)


def test_pt_to_dt_observation_eq2_includes_exec() -> None:
    result = compute_pt_to_dt_observation(producer_time=100.0, receipt_time=100.3, exec_seconds=0.05)
    assert result.value == pytest.approx(0.35)
    assert result.raw_value == pytest.approx(0.35)
    assert result.negative is False


def test_pt_to_dt_observation_clamps_negative_and_flags_it() -> None:
    # Producer clock ahead of the collector's: the raw observation is negative.
    result = compute_pt_to_dt_observation(producer_time=100.5, receipt_time=100.0, exec_seconds=0.0)
    assert result.raw_value == pytest.approx(-0.5)
    assert result.value == 0.0
    assert result.negative is True


def test_dt_to_pt_observation_eq7() -> None:
    result = compute_dt_to_pt_observation(dt_request_time=10.0, pt_ack_time=10.8, pt_to_dt_observation=0.05)
    assert result.value == pytest.approx(0.85)
    assert result.negative is False


# --------------------------------------------------------------------------- #
# Collector.process_cloudevent — malformed handling, exec inclusion, clamping
# --------------------------------------------------------------------------- #


def test_missing_time_is_rejected_as_malformed() -> None:
    collector, clock, _ = make_collector()
    event = make_event(producer_time=None)
    status, body = collector.process_cloudevent(event, receipt_time=clock.now())
    assert status == 400
    assert "time" in body["error"]
    assert collector.metrics.events_malformed.get() == 1.0
    assert collector.store.observation_count(SeriesKey("airq", "airq-1", PT_TO_DT)) == 0


def test_missing_source_is_rejected_as_malformed() -> None:
    collector, clock, _ = make_collector()
    event = CloudEvent(id="1", source="", type="ktwin.real.airq", time=clock.now())
    status, _body = collector.process_cloudevent(event, receipt_time=clock.now())
    assert status == 400
    assert collector.metrics.events_malformed.get() == 1.0


def test_type_without_real_or_virtual_prefix_is_rejected_as_malformed() -> None:
    collector, clock, _ = make_collector()
    event = CloudEvent(id="1", source="airq-1", type="not-a-ktwin-type", time=clock.now())
    status, _body = collector.process_cloudevent(event, receipt_time=clock.now())
    assert status == 400
    assert collector.metrics.events_malformed.get() == 1.0


def test_negative_observation_is_clamped_and_counted() -> None:
    collector, clock, _ = make_collector()
    clock.set(100.0)
    event = make_event(producer_time=100.5)  # "ahead" producer clock
    status, _ = collector.process_cloudevent(event, receipt_time=clock.now())
    assert status == 204
    key = SeriesKey("airq", "airq-1", PT_TO_DT)
    assert collector.store.observation_count(key) == 1
    assert collector.store.observation_count_at_most(key, 0.0) == 1  # clamped to 0.0
    labels = collector.metrics.labels("airq", "airq-1", PT_TO_DT)
    assert collector.metrics.negative_observations.get(labels) == 1.0


def test_exec_extension_is_included_in_the_observation() -> None:
    collector, clock, _ = make_collector()
    clock.set(0.3)
    # producer_time=0.0 makes receipt-producer exact (subtracting zero is exact in
    # IEEE 754); 0.3s network + 0.05s exec = 0.35s with no floating-point rounding.
    event = make_event(producer_time=0.0, exec_ms=50.0)
    status, _ = collector.process_cloudevent(event, receipt_time=clock.now())
    assert status == 204
    key = SeriesKey("airq", "airq-1", PT_TO_DT)
    assert collector.store.observation_count_at_most(key, 0.35) == 1
    assert collector.store.observation_count_at_most(key, 0.34) == 0


# --------------------------------------------------------------------------- #
# Eq. (4): T is the empirical CDF at T_d
# --------------------------------------------------------------------------- #


def test_timeliness_is_the_empirical_cdf_at_td() -> None:
    collector, clock, _ = make_collector(td=0.2, window_seconds=100.0)
    values = [0.01, 0.02, 0.05, 0.08, 0.1, 0.15, 0.19, 0.2, 0.02, 0.9]
    for value in values:
        clock.set(value)
        # producer_time=0.0 makes receipt-producer exact (subtracting zero is
        # exact in IEEE 754), so the observation equals `value` bit-for-bit --
        # required for the boundary case (value == T_d == 0.2) to compare
        # exactly rather than landing a rounding epsilon on the wrong side.
        event = make_event(producer_time=0.0)
        status, _ = collector.process_cloudevent(event, receipt_time=clock.now())
        assert status == 204

    text = collector.render_metrics()
    labels = collector.metrics.labels("airq", "airq-1", PT_TO_DT)
    assert collector.metrics.timeliness.get(labels) == pytest.approx(0.9)

    assert (
        'ktwin_observation_seconds_bucket{twin_interface="airq",twin_instance="airq-1",'
        'direction="pt_to_dt",le="0.2"} 9.0' in text
    )
    assert (
        'ktwin_observation_seconds_count{twin_interface="airq",twin_instance="airq-1",'
        'direction="pt_to_dt"} 10.0' in text
    )
    # T computed in-process must agree with bucket/count read the way PromQL would do it.
    assert 9.0 / 10.0 == pytest.approx(collector.metrics.timeliness.get(labels))


# --------------------------------------------------------------------------- #
# Eq. (5): Reliability
# --------------------------------------------------------------------------- #


def test_reliability_caps_at_one_when_updates_exceed_expected() -> None:
    collector, clock, _ = make_collector(period=1.0, window_seconds=10.0)  # u_expected = 1/s -> 10 expected
    base = 2000.0
    for i in range(15):  # more than expected in the window
        clock.set(base + i * (10.0 / 15))
        event = make_event(producer_time=clock.now())
        status, _ = collector.process_cloudevent(event, receipt_time=clock.now())
        assert status == 204
    collector.recompute_gauges(clock.now())
    labels = collector.metrics.labels("airq", "airq-1", PT_TO_DT)
    assert collector.metrics.reliability.get(labels) == 1.0


def test_reliability_drops_below_one_on_dropped_updates() -> None:
    collector, clock, _ = make_collector(period=1.0, window_seconds=10.0)  # u_expected = 1/s -> 10 expected
    base = 3000.0
    for i in range(5):  # half of expected
        clock.set(base + i * 2.0)
        event = make_event(producer_time=clock.now())
        status, _ = collector.process_cloudevent(event, receipt_time=clock.now())
        assert status == 204
    collector.recompute_gauges(clock.now())
    labels = collector.metrics.labels("airq", "airq-1", PT_TO_DT)
    assert collector.metrics.reliability.get(labels) == pytest.approx(0.5)


# --------------------------------------------------------------------------- #
# Eq. (6): A = 1 for PT->DT, by definition
# --------------------------------------------------------------------------- #


def test_availability_pt_to_dt_is_always_one_by_the_published_definition() -> None:
    """ADR-0005 decision point 2: A = 1 for PT->DT is the *published* definition
    (Bellavista et al.: "there are no digital actions to be performed, A = 1"),
    not a testbed simplification — so it must hold even when T and R are bad.
    """
    collector, _clock, _config = make_collector(period=1.0, window_seconds=10.0)
    # No events at all: R = 0.0, T is undefined -- A must still be exactly 1.0.
    result = collector.store.odte_pt_to_dt("airq", "airq-1", 0.2, 1.0)
    assert result.availability == 1.0
    assert result.timeliness is None
    assert result.reliability == 0.0

    # And with plenty of good traffic too.
    clock = _clock
    clock.set(4000.0)
    event = make_event(producer_time=clock.now() - 0.01)
    collector.process_cloudevent(event, receipt_time=clock.now())
    result = collector.store.odte_pt_to_dt("airq", "airq-1", 0.2, 1.0)
    assert result.availability == 1.0


# --------------------------------------------------------------------------- #
# Eqs. (7)-(11): DT->PT direction
# --------------------------------------------------------------------------- #


def test_dt_to_pt_action_completion_reliability_and_heartbeat_availability() -> None:
    collector, clock, _config = make_collector(
        period=1.0, window_seconds=10.0, enable_dt_to_pt=True, action_td=0.5, expected_heartbeats=1.0
    )
    base = 5000.0

    # 4 actions requested, 3 completed and correlated -> R = 3/4.
    for i in range(4):
        clock.set(base + i)
        request_event = make_event(
            producer_time=clock.now(), extra_ext={"actionphase": "requested", "actionid": f"a{i}"}
        )
        status, _ = collector.process_cloudevent(request_event, receipt_time=clock.now())
        assert status == 204

    for i in range(3):
        clock.set(base + i + 0.2)
        ack_event = make_event(
            producer_time=clock.now(), extra_ext={"actionphase": "completed", "actionid": f"a{i}"}
        )
        status, _ = collector.process_cloudevent(ack_event, receipt_time=clock.now())
        assert status == 204

    # Heartbeats: expected 1/s, deliver 5 over a 10s window -> A = 0.5.
    for i in range(5):
        clock.set(base + i * 2.0)
        status, _ = collector.process_heartbeat("airq", "airq-1", receipt_time=clock.now())
        assert status == 204

    now = base + 10.0
    collector.recompute_gauges(now)

    result = collector.store.odte_dt_to_pt("airq", "airq-1", 0.5, 1.0)
    assert result.reliability == pytest.approx(0.75)
    assert result.availability == pytest.approx(0.5)
    assert result.timeliness == pytest.approx(1.0)  # each correlated ack observation was 0.2s <= 0.5s T_d
    assert result.odte == pytest.approx(1.0 * 0.75 * 0.5)

    labels = collector.metrics.labels("airq", "airq-1", DT_TO_PT)
    assert collector.metrics.reliability.get(labels) == pytest.approx(0.75)
    assert collector.metrics.availability.get(labels) == pytest.approx(0.5)


def test_dt_to_pt_reliability_is_undefined_with_no_actions_requested() -> None:
    collector, _clock, _config = make_collector(
        enable_dt_to_pt=True, action_td=0.5, expected_heartbeats=1.0
    )
    result = collector.store.odte_dt_to_pt("airq", "unseen-1", 0.5, 1.0)
    assert result.reliability is None
    assert result.odte is None


def test_heartbeat_rejected_for_interface_without_dt_to_pt_enabled() -> None:
    collector, clock, _config = make_collector(enable_dt_to_pt=False)
    status, body = collector.process_heartbeat("airq", "airq-1", receipt_time=clock.now())
    assert status == 400
    assert "DT->PT" in body["error"]


# --------------------------------------------------------------------------- #
# Eq. (12): never a combined ODTE across directions
# --------------------------------------------------------------------------- #


def test_snapshot_never_combines_odte_across_directions() -> None:
    collector, clock, _config = make_collector(
        period=1.0, window_seconds=10.0, enable_dt_to_pt=True, action_td=0.5, expected_heartbeats=1.0
    )
    clock.set(1.0)
    event = make_event(producer_time=1.0 - 0.05)
    collector.process_cloudevent(event, receipt_time=clock.now())

    snapshot = collector.snapshot(now=clock.now())
    instance = snapshot["instances"]["airq-1"]
    assert set(instance) >= {"pt_to_dt", "dt_to_pt"}
    assert "odte" not in instance  # no bare combined key at the instance level
    assert instance["pt_to_dt"]["odte"] is not None
    assert instance["dt_to_pt"]["odte"] is None  # no DT->PT traffic recorded yet

    def _walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                assert key not in ("combined_odte", "overall_odte", "both_directions")
                _walk(value)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(snapshot)


# --------------------------------------------------------------------------- #
# Sliding-window pruning
# --------------------------------------------------------------------------- #


def test_sliding_window_pruning_stops_counting_old_observations() -> None:
    collector, clock, _config = make_collector(period=1.0, window_seconds=5.0)
    clock.set(0.0)
    event = make_event(producer_time=-0.05)
    collector.process_cloudevent(event, receipt_time=clock.now())
    key = SeriesKey("airq", "airq-1", PT_TO_DT)
    assert collector.store.observation_count(key) == 1

    collector.store.prune_all(100.0)  # now = 100, window = 5s -> long gone
    assert collector.store.observation_count(key) == 0

    collector.recompute_gauges(100.0)
    labels = collector.metrics.labels("airq", "airq-1", PT_TO_DT)
    assert collector.metrics.timeliness.get(labels) is None  # cleared, not left stale
    assert collector.metrics.reliability.get(labels) == 0.0  # 0 arrivals is a real R = 0.0


# --------------------------------------------------------------------------- #
# aggregate.py
# --------------------------------------------------------------------------- #


def test_aggregate_values_mean_and_weakest_link() -> None:
    result = aggregate_values([0.9, 0.5, None])
    assert result.mean == pytest.approx(0.7)
    assert result.minimum == 0.5
    assert result.n == 2

    empty = aggregate_values([None, None])
    assert empty.mean is None
    assert empty.minimum is None
    assert empty.n == 0


def test_group_instances_by_interface_and_interfaces_by_system() -> None:
    grouped = group_instances_by_interface({"airq-001": "airq", "airq-002": "airq", "light-001": "streetlight"})
    assert grouped == {"airq": ["airq-001", "airq-002"], "streetlight": ["light-001"]}

    systems = group_interfaces_by_system({"airq": "environment"}, ["airq", "streetlight"])
    assert systems == {"environment": ["airq"], "system": ["streetlight"]}


def test_interface_level_aggregate_of_two_instances_mean_and_min() -> None:
    collector, clock, _config = make_collector(period=1.0, window_seconds=100.0)
    base = 6000.0

    clock.set(base)  # instance airq-1: on time -> T = 1.0
    event1 = make_event(instance="airq-1", producer_time=base - 0.01)
    collector.process_cloudevent(event1, receipt_time=clock.now())

    clock.set(base + 1)  # instance airq-2: late -> T = 0.0
    event2 = make_event(instance="airq-2", producer_time=(base + 1) - 5.0)
    collector.process_cloudevent(event2, receipt_time=clock.now())

    snapshot = collector.snapshot(now=base + 1)
    timeliness = snapshot["interfaces"]["airq"]["pt_to_dt"]["timeliness"]
    assert timeliness["n"] == 2
    assert timeliness["mean"] == pytest.approx(0.5)
    assert timeliness["min"] == pytest.approx(0.0)


# --------------------------------------------------------------------------- #
# config.py
# --------------------------------------------------------------------------- #


def test_config_validates_td_and_period_positive() -> None:
    with pytest.raises(ConfigError):
        TwinInterfaceConfig(name="x", desired_timeliness_td=0.0, nominal_update_period=1.0)
    with pytest.raises(ConfigError):
        TwinInterfaceConfig(name="x", desired_timeliness_td=0.2, nominal_update_period=0.0)


def test_config_validates_td_is_a_histogram_bucket_boundary() -> None:
    iface = TwinInterfaceConfig(name="airq", desired_timeliness_td=0.3, nominal_update_period=1.0)
    with pytest.raises(ConfigError):
        CollectorConfig(interfaces={"airq": iface}, histogram_buckets=(0.1, 0.2, 0.5))


def test_config_requires_expected_heartbeats_when_dt_to_pt_enabled() -> None:
    with pytest.raises(ConfigError):
        TwinInterfaceConfig(
            name="airq", desired_timeliness_td=0.2, nominal_update_period=1.0, enable_dt_to_pt=True
        )


def test_load_from_json_parses_durations_and_defaults(tmp_path) -> None:  # type: ignore[no-untyped-def]
    payload = {
        "window_seconds": "5m",
        "listen_port": 9090,
        "interfaces": {"airq": {"desired_timeliness_td": 0.2, "nominal_update_period": 10}},
        "instance_interface_map": {"airq-001": "airq"},
        "histogram_buckets": [0.05, 0.1, 0.2, 0.5, 1.0],
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps(payload))
    config = load_from_json(path)
    assert config.window_seconds == pytest.approx(300.0)
    assert config.listen_port == 9090
    assert config.interfaces["airq"].desired_timeliness_td == pytest.approx(0.2)
    assert config.interfaces["airq"].nominal_update_period == pytest.approx(10.0)


def test_load_from_json_env_overrides(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("KTWIN_ODTE_LISTEN_PORT", "9999")
    config = load_from_json({"interfaces": {}})
    assert config.listen_port == 9999


# --------------------------------------------------------------------------- #
# End-to-end over a real HTTP socket
# --------------------------------------------------------------------------- #


def test_end_to_end_http_binary_structured_and_malformed() -> None:
    iface = TwinInterfaceConfig(name="airq", desired_timeliness_td=0.2, nominal_update_period=1.0)
    config = CollectorConfig(
        window_seconds=300.0, interfaces={"airq": iface}, histogram_buckets=(0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0)
    )
    collector = Collector(config, clock=SystemClock(), registry=Registry())

    with serve(build_routes(collector), host="127.0.0.1", port=0) as server:
        base_url = f"http://127.0.0.1:{server.port}"
        now = time.time()

        binary_event = CloudEvent(
            id="bin-1",
            source="airq-1",
            type="ktwin.real.airq",
            time=now - 0.05,
        )
        headers, body = to_http(binary_event, structured=False)
        request = urllib.request.Request(f"{base_url}/events", data=body, headers=headers, method="POST")
        with urllib.request.urlopen(request, timeout=5) as response:
            assert response.status == 204

        structured_event = CloudEvent(
            id="struct-1",
            source="airq-2",
            type="ktwin.real.airq",
            time=now - 0.05,
        )
        headers, body = to_http(structured_event, structured=True)
        request = urllib.request.Request(f"{base_url}/", data=body, headers=headers, method="POST")
        with urllib.request.urlopen(request, timeout=5) as response:
            assert response.status == 204

        with urllib.request.urlopen(f"{base_url}/metrics", timeout=5) as response:
            text = response.read().decode()
        assert "ktwin_observation_seconds_bucket" in text
        assert 'twin_interface="airq"' in text
        assert "ktwin_timeliness" in text
        assert "ktwin_reliability" in text
        assert "ktwin_availability" in text
        assert "ktwin_odte" in text

        with urllib.request.urlopen(f"{base_url}/odte", timeout=5) as response:
            snapshot = json.loads(response.read().decode())
        assert "airq-1" in snapshot["instances"]
        assert "airq-2" in snapshot["instances"]

        malformed = urllib.request.Request(
            f"{base_url}/events", data=b"not a cloudevent", headers={"Content-Type": "text/plain"}, method="POST"
        )
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            urllib.request.urlopen(malformed, timeout=5)
        assert excinfo.value.code == 400
        # An HTTPError *is* a response object and holds the socket open; closing
        # it keeps the suite free of ResourceWarnings (the strict warning filter
        # in pyproject.toml turns those into failures, deliberately).
        excinfo.value.close()

        with urllib.request.urlopen(f"{base_url}/metrics", timeout=5) as response:
            text_after = response.read().decode()
        assert "ktwin_collector_events_malformed_total 1.0" in text_after

        # Still serving after the malformed POST.
        with urllib.request.urlopen(f"{base_url}/healthz", timeout=5) as response:
            assert response.status == 200


# --------------------------------------------------------------------------- #
# Bounded input on an unauthenticated sink (ADR-0014)
# --------------------------------------------------------------------------- #


def test_event_for_unconfigured_interface_is_rejected_and_counted() -> None:
    """An interface with no configured T_d has no computable T (ADR-0005), and
    accepting it would create series keyed by unvalidated event data."""
    collector, clock, _config = make_collector()
    clock.set(100.0)

    event = make_event(producer_time=99.9, interface="not-configured")
    status, body = collector.process_cloudevent(event, receipt_time=clock.now())

    assert status == 400
    assert body is not None and "not configured" in body["error"]
    assert collector.metrics.events_unknown_interface.get() == 1.0
    # Nothing was stored, so no series was created for it.
    assert collector.store.instance_count("not-configured") == 0
    assert "not-configured" not in collector.render_metrics()


def test_instance_cap_rejects_new_instances_but_not_known_ones() -> None:
    collector, clock, _config = make_collector()
    object.__setattr__(collector.config, "max_instances_per_interface", 2)
    clock.set(100.0)

    for index in (1, 2):
        status, _body = collector.process_cloudevent(
            make_event(instance=f"airq-{index}", producer_time=99.95), receipt_time=clock.now()
        )
        assert status == 204

    # A third distinct instance is refused...
    status, body = collector.process_cloudevent(
        make_event(instance="airq-3", producer_time=99.95), receipt_time=clock.now()
    )
    assert status == 429
    assert body is not None and "maximum" in body["error"]
    assert collector.metrics.events_instance_cap.get() == 1.0
    assert collector.store.instance_count("airq") == 2

    # ...while the instances already tracked keep working.
    clock.advance(1.0)
    status, _body = collector.process_cloudevent(
        make_event(instance="airq-1", producer_time=clock.now() - 0.05), receipt_time=clock.now()
    )
    assert status == 204


def test_instance_cap_of_zero_disables_the_cap() -> None:
    collector, clock, _config = make_collector()
    object.__setattr__(collector.config, "max_instances_per_interface", 0)
    clock.set(100.0)
    for index in range(5):
        status, _body = collector.process_cloudevent(
            make_event(instance=f"airq-{index}", producer_time=99.95), receipt_time=clock.now()
        )
        assert status == 204
    assert collector.store.instance_count("airq") == 5
    assert collector.metrics.events_instance_cap.get() == 0.0


def test_config_rejects_a_negative_instance_cap() -> None:
    with pytest.raises(ConfigError):
        CollectorConfig(
            interfaces={"airq": TwinInterfaceConfig(name="airq", desired_timeliness_td=0.2, nominal_update_period=1.0)},
            histogram_buckets=(0.2,),
            max_instances_per_interface=-1,
        )


# --------------------------------------------------------------------------- #
# Completion events (campaign 2, ADR-0029)
# --------------------------------------------------------------------------- #


def _completion(produced: str | None, completed: str | None, *, instance: str = "airq-1",
                exec_ms: str = "15.000", received: float = 100.0) -> CloudEvent:
    extensions = {"execmillis": exec_ms, "originalid": "orig-1"}
    if produced is not None:
        extensions["producedtime"] = produced
    if completed is not None:
        extensions["completedtime"] = completed
    return CloudEvent(id="c-1", source=instance, type="ktwin.completion.airq", time=received,
                      extensions=extensions)


def test_a_completion_is_measured_from_production_to_completion_only() -> None:
    """Neither the receipt time nor execmillis enters the observation: both
    instants travel in the event, so the completion's own delivery is
    excluded, and execmillis is already inside the span."""
    collector, clock, _ = make_collector(td=0.2, window_seconds=60.0)
    clock.set(500.0)
    status, _ = collector.process_cloudevent(
        _completion("1970-01-01T00:01:40.000Z", "1970-01-01T00:01:40.150Z"), receipt_time=500.0
    )
    assert status == 204
    collector.recompute_gauges(500.0)
    result = collector.store.odte_pt_to_dt("airq", "airq-1", 0.2, 1.0)
    assert collector.store.observation_count(SeriesKey("airq", "airq-1", PT_TO_DT)) == 1
    assert result.timeliness == pytest.approx(1.0)  # 0.15 s <= T_d 0.2 s, despite a 400 s receipt delay
    late = _completion("1970-01-01T00:01:40.000Z", "1970-01-01T00:01:40.300Z", instance="airq-2")
    collector.process_cloudevent(late, receipt_time=500.0)
    assert collector.store.timeliness(SeriesKey("airq", "airq-2", PT_TO_DT), 0.2) == pytest.approx(0.0)


def test_a_completion_without_both_times_is_malformed_not_guessed() -> None:
    collector, _, _ = make_collector()
    for event in (_completion(None, "1970-01-01T00:00:01Z"), _completion("1970-01-01T00:00:01Z", None),
                  _completion("yesterday", "1970-01-01T00:00:01Z")):
        status, body = collector.process_cloudevent(event, receipt_time=10.0)
        assert status == 400 and "completedtime" in body["error"]
    assert collector.store.observation_count(SeriesKey("airq", "airq-1", PT_TO_DT)) == 0
    assert "ktwin_collector_events_malformed_total 3" in collector.render_metrics()


def test_an_instance_whose_window_empties_scores_odte_zero_not_nothing() -> None:
    """A twin that stops completing must show as ODTE 0, not drop out."""
    collector, clock, _ = make_collector(td=0.2, period=1.0, window_seconds=10.0)
    collector.process_cloudevent(make_event(producer_time=0.0), receipt_time=0.05)
    clock.set(30.0)  # the only observation has left the 10 s window
    text = collector.render_metrics()
    odte_lines = [l for l in text.splitlines() if l.startswith("ktwin_odte{") and 'twin_instance="airq-1"' in l]
    assert len(odte_lines) == 1 and float(odte_lines[0].rsplit(" ", 1)[1]) == 0.0
    assert not [l for l in text.splitlines() if l.startswith("ktwin_timeliness{") and 'twin_instance="airq-1"' in l]


def test_the_default_buckets_reach_ten_minutes() -> None:
    from odte_collector.config import DEFAULT_HISTOGRAM_BUCKETS
    assert max(DEFAULT_HISTOGRAM_BUCKETS) == 600.0


def test_campaign4_latency_edges_are_added_without_losing_any_earlier_edge() -> None:
    """Item 30 (docs/campaign-4-findings.md): finer edges for the latency
    ratio, while every campaign 2/3 edge (and so every T_d boundary,
    ADR-0005) stays exactly where it was."""
    from odte_collector.config import CAMPAIGN4_LATENCY_EDGES, DEFAULT_HISTOGRAM_BUCKETS
    earlier = (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0, 600.0)
    assert CAMPAIGN4_LATENCY_EDGES == (0.075, 0.15, 0.3, 0.75, 1.5, 3.0)
    assert set(DEFAULT_HISTOGRAM_BUCKETS) == set(earlier) | set(CAMPAIGN4_LATENCY_EDGES)
    assert list(DEFAULT_HISTOGRAM_BUCKETS) == sorted(DEFAULT_HISTOGRAM_BUCKETS)


def test_the_finer_edges_are_rendered_as_exact_le_labels() -> None:
    from odte_collector.config import DEFAULT_HISTOGRAM_BUCKETS
    from odte_collector.metrics import Metrics
    from ktwin_common.promtext import Registry

    metrics = Metrics(Registry(), DEFAULT_HISTOGRAM_BUCKETS)
    metrics.observation_seconds.observe(
        0.12, {"twin_interface": "a", "twin_instance": "a-1", "direction": "pt_to_dt"})
    text = metrics.registry.render()
    for le in ("0.075", "0.15", "0.3", "0.75", "1.5", "3.0", "2.0"):
        assert f'le="{le}"' in text, le
    below = next(l for l in text.splitlines() if 'le="0.1"' in l)
    above = next(l for l in text.splitlines() if 'le="0.15"' in l)
    assert float(below.rsplit(" ", 1)[1]) == 0.0 and float(above.rsplit(" ", 1)[1]) == 1.0
