"""Tests for the sample Twin Services (docs/design.md; ADR-0005 t_exec).

Covers the echo service's ``execmillis`` extension, downstream-sink
forwarding, malformed-input handling, and the anomaly service's two
detectors, plus CloudEvents round-tripping in both binary and structured
HTTP content modes.
"""

from __future__ import annotations

import json
import random
import time
import urllib.error
import urllib.request
import uuid

from ktwin_common.cloudevents import CloudEvent, from_http, to_http
from ktwin_common.httpsrv import Request, Response, Route, empty_response, serve

from twin_services.anomaly_service import AnomalyService, AnomalyServiceConfig
from twin_services.echo_service import EchoService, EchoServiceConfig, build_routes as echo_routes


def _make_event(instance: str, value: float, *, event_type: str = "ktwin.real.airq") -> CloudEvent:
    return CloudEvent(
        id=str(uuid.uuid4()),
        source=instance,
        type=event_type,
        time=time.time(),
        data={"value": value},
    )


# --------------------------------------------------------------------------- #
# echo_service
# --------------------------------------------------------------------------- #


def test_echo_service_sets_plausible_execmillis() -> None:
    fast = EchoService(EchoServiceConfig(work_ms=0.0))
    slow = EchoService(EchoServiceConfig(work_ms=40.0))

    fast_response = fast.handle_event(_make_event("dev-1", 1.0))
    slow_response = slow.handle_event(_make_event("dev-1", 1.0))

    fast_ms = fast_response.ext_float("execmillis")
    slow_ms = slow_response.ext_float("execmillis")
    assert fast_ms is not None and fast_ms > 0.0
    assert slow_ms is not None and slow_ms > fast_ms
    assert slow_ms >= 30.0  # busy-work floor, generous tolerance for CI jitter

    # State was actually updated.
    assert fast.state["dev-1"] == {"value": 1.0}

    # Instance/interface addressing follows the real dispatcher's convention:
    # source (not subject) for instance, a ktwin.virtual.<interface> type.
    assert fast_response.source == "dev-1"
    assert fast_response.type == "ktwin.virtual.airq"


def test_echo_service_forwards_to_downstream_sink() -> None:
    received: list[CloudEvent] = []

    def sink_handler(request: Request) -> Response:
        received.append(from_http(request.headers, request.body))
        return empty_response(204)

    with serve([Route("POST", "/sink", sink_handler)], host="127.0.0.1", port=0) as sink_server:
        sink_url = f"http://127.0.0.1:{sink_server.port}/sink"
        service = EchoService(EchoServiceConfig(work_ms=0.0, sink_url=sink_url))
        response_event = service.handle_event(_make_event("dev-2", 5.0))
        forwarded = service.forward(response_event)
        assert forwarded is True

    assert len(received) == 1
    assert received[0].source == "dev-2"
    assert received[0].ext("execmillis") is not None
    assert service.events_forwarded.get() == 1.0


def test_echo_service_forward_failure_is_counted_not_raised() -> None:
    # Nothing listens on this URL: the connection should fail cleanly.
    service = EchoService(EchoServiceConfig(work_ms=0.0, sink_url="http://127.0.0.1:1/sink", sink_timeout=1.0))
    response_event = service.handle_event(_make_event("dev-x", 1.0))
    forwarded = service.forward(response_event)
    assert forwarded is False
    assert service.forward_errors.get() == 1.0


def test_echo_service_http_rejects_malformed_and_keeps_serving() -> None:
    service = EchoService(EchoServiceConfig(work_ms=0.0))
    with serve(echo_routes(service), host="127.0.0.1", port=0) as server:
        base = f"http://127.0.0.1:{server.port}"

        request = urllib.request.Request(f"{base}/events", data=b"not a cloudevent", method="POST")
        try:
            urllib.request.urlopen(request, timeout=5)
            assert False, "expected HTTPError"
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
            exc.close()  # an HTTPError holds the response socket open
        assert service.events_malformed.get() == 1.0

        # Still serving after the failure, and a well-formed event now works.
        good_event = _make_event("dev-3", 1.0)
        headers, body = to_http(good_event, structured=True)
        request = urllib.request.Request(f"{base}/events", data=body, headers=headers, method="POST")
        with urllib.request.urlopen(request, timeout=5) as response:
            assert response.status == 200
            decoded = from_http(dict(response.headers), response.read())
        assert decoded.source == "dev-3"
        assert decoded.ext("execmillis") is not None


def test_echo_service_roundtrips_binary_and_structured_cloudevents() -> None:
    service = EchoService(EchoServiceConfig(work_ms=0.0))
    with serve(echo_routes(service), host="127.0.0.1", port=0) as server:
        base = f"http://127.0.0.1:{server.port}"
        event = _make_event("dev-4", 9.0)

        for structured in (False, True):
            headers, body = to_http(event, structured=structured)
            request = urllib.request.Request(f"{base}/events", data=body, headers=headers, method="POST")
            with urllib.request.urlopen(request, timeout=5) as response:
                assert response.status == 200
                decoded = from_http(dict(response.headers), response.read())
            assert decoded.source == "dev-4"
            assert decoded.ext("execmillis") is not None


# --------------------------------------------------------------------------- #
# anomaly_service
# --------------------------------------------------------------------------- #


def test_anomaly_service_flags_spike_not_stationary_with_both_detectors() -> None:
    service = AnomalyService(AnomalyServiceConfig(detector="both"))
    rng = random.Random(0)
    stationary = [50.0 + rng.uniform(-0.3, 0.3) for _ in range(40)]

    for value in stationary:
        anomalies = service.handle_event(_make_event("sensor-1", value))
        assert anomalies == []  # a stationary series must never be flagged

    spike_anomalies = service.handle_event(_make_event("sensor-1", 500.0))
    flagged_names = {event.data_dict()["detector"] for event in spike_anomalies}
    assert flagged_names == {"ewma", "mad_zscore"}
    assert service.anomalies_flagged.get({"detector": "ewma"}) == 1.0
    assert service.anomalies_flagged.get({"detector": "mad_zscore"}) == 1.0


def test_anomaly_service_single_detector_mode() -> None:
    service = AnomalyService(AnomalyServiceConfig(detector="ewma"))
    rng = random.Random(1)
    for value in (50.0 + rng.uniform(-0.3, 0.3) for _ in range(20)):
        service.handle_event(_make_event("sensor-2", value))
    anomalies = service.handle_event(_make_event("sensor-2", 500.0))
    assert {event.data_dict()["detector"] for event in anomalies} == {"ewma"}


def test_anomaly_service_http_rejects_malformed_and_missing_field() -> None:
    from twin_services.anomaly_service import build_routes as anomaly_routes

    service = AnomalyService(AnomalyServiceConfig())
    with serve(anomaly_routes(service), host="127.0.0.1", port=0) as server:
        base = f"http://127.0.0.1:{server.port}"

        # Malformed CloudEvent.
        request = urllib.request.Request(f"{base}/events", data=b"garbage", method="POST")
        try:
            urllib.request.urlopen(request, timeout=5)
            assert False, "expected HTTPError"
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
            exc.close()  # an HTTPError holds the response socket open
        assert service.events_malformed.get() == 1.0

        # Well-formed CloudEvent but missing the monitored field.
        event = CloudEvent(id="1", source="dev-5", type="ktwin.real.x", time=time.time(), data={})
        headers, body = to_http(event, structured=True)
        request = urllib.request.Request(f"{base}/events", data=body, headers=headers, method="POST")
        try:
            urllib.request.urlopen(request, timeout=5)
            assert False, "expected HTTPError"
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
            exc.close()  # an HTTPError holds the response socket open
        assert service.events_malformed.get() == 2.0

        # Still serving: a good event returns 204 (no anomaly on the first sample).
        good_event = _make_event("dev-6", 1.0)
        headers, body = to_http(good_event, structured=True)
        request = urllib.request.Request(f"{base}/events", data=body, headers=headers, method="POST")
        with urllib.request.urlopen(request, timeout=5) as response:
            assert response.status == 204


def test_anomaly_service_forwards_flagged_anomalies_to_sink() -> None:
    received: list[CloudEvent] = []

    def sink_handler(request: Request) -> Response:
        received.append(from_http(request.headers, request.body))
        return empty_response(204)

    with serve([Route("POST", "/sink", sink_handler)], host="127.0.0.1", port=0) as sink_server:
        sink_url = f"http://127.0.0.1:{sink_server.port}/sink"
        service = AnomalyService(AnomalyServiceConfig(detector="ewma", sink_url=sink_url))
        rng = random.Random(2)
        for value in (50.0 + rng.uniform(-0.3, 0.3) for _ in range(20)):
            service.handle_event(_make_event("sensor-3", value))
        anomalies = service.handle_event(_make_event("sensor-3", 500.0))
        for anomaly_event in anomalies:
            assert service.forward(anomaly_event) is True

    assert len(received) == len(anomalies) == 1
    assert received[0].data_dict()["detector"] == "ewma"
