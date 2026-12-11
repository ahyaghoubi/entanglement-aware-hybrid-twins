"""Tests for the shared helpers.

These lock the API contract every other component builds on, and in particular
the histogram semantics ADR-0005 depends on.
"""

from __future__ import annotations

import base64
import json
import math
import urllib.request

import pytest

from ktwin_common import promtext
from ktwin_common.cloudevents import CloudEvent, CloudEventError, from_http, to_http
from ktwin_common.httpclient import FakeTransport, HttpClient, HttpError
from ktwin_common.httpsrv import Route, json_response, serve, text_response
from ktwin_common.timeutil import (
    FixedClock,
    format_rfc3339,
    parse_duration,
    parse_rfc3339,
)

# --------------------------------------------------------------------------- #
# timeutil
# --------------------------------------------------------------------------- #


def test_parse_rfc3339_epoch_and_fractions() -> None:
    assert parse_rfc3339("1970-01-01T00:00:00Z") == 0.0
    assert parse_rfc3339("1970-01-01T00:00:01Z") == 1.0
    assert parse_rfc3339("2026-09-02T10:00:00.250Z") - parse_rfc3339(
        "2026-09-02T10:00:00Z"
    ) == pytest.approx(0.25)


def test_parse_rfc3339_offsets_match_utc() -> None:
    utc = parse_rfc3339("2026-09-02T10:00:00Z")
    assert parse_rfc3339("2026-09-02T12:00:00+02:00") == utc
    assert parse_rfc3339("2026-09-02T08:00:00-02:00") == utc
    assert parse_rfc3339("2026-09-02T12:00:00+0200") == utc


def test_parse_rfc3339_known_absolute_value() -> None:
    # 2026-01-01T00:00:00Z. Cross-checked against a leap-year-aware count of
    # days since the epoch (14 leap days between 1970 and 2026).
    expected = ((2026 - 1970) * 365 + 14) * 86400
    assert parse_rfc3339("2026-01-01T00:00:00Z") == float(expected)


@pytest.mark.parametrize(
    "bad",
    ["", "not a time", "2026-09-02", "2026-13-02T00:00:00Z", "2026-09-02T00:00:00"],
)
def test_parse_rfc3339_rejects_malformed(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_rfc3339(bad)


def test_format_rfc3339_roundtrip() -> None:
    epoch = parse_rfc3339("2026-09-02T10:00:00.250Z")
    assert format_rfc3339(epoch) == "2026-09-02T10:00:00.250Z"
    assert parse_rfc3339(format_rfc3339(epoch)) == pytest.approx(epoch)


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("200ms", 0.2),
        ("5m", 300.0),
        ("1h30m", 5400.0),
        ("2s", 2.0),
        ("1d", 86400.0),
        ("750us", 0.00075),
        ("30", 30.0),
    ],
)
def test_parse_duration(text: str, seconds: float) -> None:
    assert parse_duration(text) == pytest.approx(seconds)


@pytest.mark.parametrize("bad", ["", "5x", "m5", "5m3"])
def test_parse_duration_rejects_malformed(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_duration(bad)


def test_fixed_clock_is_deterministic() -> None:
    clock = FixedClock(100.0)
    assert clock.now() == 100.0
    clock.advance(2.5)
    assert clock.now() == 102.5
    clock.set(0.0)
    assert clock.now() == 0.0


# --------------------------------------------------------------------------- #
# cloudevents
# --------------------------------------------------------------------------- #


def test_from_http_binary_mode() -> None:
    headers = {
        "Ce-Specversion": "1.0",
        "Ce-Id": "abc",
        "Ce-Source": "ktwin/device/sensor-1",
        "Ce-Type": "ktwin.real.ngsi-ld.city.airqualityobserved",
        "Ce-Subject": "airq-001",
        "Ce-Time": "2026-09-02T10:00:00.100Z",
        "Ce-Execmillis": "12.5",
        "Content-Type": "application/json",
    }
    event = from_http(headers, b'{"pm25": 7.5}')
    assert event.id == "abc"
    assert event.subject == "airq-001"
    assert event.time == pytest.approx(parse_rfc3339("2026-09-02T10:00:00.100Z"))
    assert event.data_dict()["pm25"] == 7.5
    assert event.ext("execmillis") == "12.5"
    assert event.ext_float("execmillis") == pytest.approx(12.5)
    assert event.ext_float("missing", 0.0) == 0.0


def test_from_http_structured_mode() -> None:
    payload = {
        "specversion": "1.0",
        "id": "xyz",
        "source": "ktwin/device/sensor-2",
        "type": "ktwin.real.streetlight",
        "time": "2026-09-02T10:00:01Z",
        "datacontenttype": "application/json",
        "data": {"lumens": 120},
        "twininterface": "streetlight",
    }
    event = from_http(
        {"Content-Type": "application/cloudevents+json; charset=utf-8"},
        json.dumps(payload).encode(),
    )
    assert event.type == "ktwin.real.streetlight"
    assert event.ext("twininterface") == "streetlight"
    assert event.data_dict()["lumens"] == 120


def test_from_http_rejects_incomplete_events() -> None:
    with pytest.raises(CloudEventError):
        from_http({"Content-Type": "application/json"}, b"{}")
    with pytest.raises(CloudEventError):
        from_http({"Ce-Id": "1"}, b"")  # no source/type


def test_from_http_rejects_bad_time() -> None:
    with pytest.raises(CloudEventError):
        from_http(
            {"Ce-Id": "1", "Ce-Source": "s", "Ce-Type": "t", "Ce-Time": "yesterday"}, b""
        )


def test_to_http_roundtrips_both_modes() -> None:
    event = CloudEvent(
        id="1",
        source="ktwin/device/x",
        type="ktwin.real.x",
        subject="x-1",
        time=parse_rfc3339("2026-09-02T10:00:00.000Z"),
        data={"v": 1},
        extensions={"execmillis": "3"},
    )
    for structured in (False, True):
        headers, body = to_http(event, structured=structured)
        decoded = from_http(headers, body)
        assert decoded.id == event.id
        assert decoded.source == event.source
        assert decoded.type == event.type
        assert decoded.subject == event.subject
        assert decoded.time == pytest.approx(event.time)
        assert decoded.data_dict() == {"v": 1}
        assert decoded.ext("execmillis") == "3"


# --------------------------------------------------------------------------- #
# promtext
# --------------------------------------------------------------------------- #


def test_counter_and_gauge_render() -> None:
    registry = promtext.Registry()
    hits = registry.counter("hits_total", "events accepted", ["twin_interface"])
    level = registry.gauge("level", "a level", ["twin_interface"])
    hits.inc({"twin_interface": "airq"})
    hits.inc({"twin_interface": "airq"}, 2)
    level.set(0.5, {"twin_interface": "airq"})
    payload = registry.render()
    assert 'hits_total{twin_interface="airq"} 3.0' in payload
    assert 'level{twin_interface="airq"} 0.5' in payload
    assert "# TYPE hits_total counter" in payload
    assert hits.get({"twin_interface": "airq"}) == 3.0


def test_metric_label_validation() -> None:
    registry = promtext.Registry()
    gauge = registry.gauge("g", "g", ["a"])
    with pytest.raises(ValueError):
        gauge.set(1.0, {"b": "x"})
    with pytest.raises(ValueError):
        gauge.set(1.0, {})
    with pytest.raises(ValueError):
        registry.gauge("g", "duplicate", ["a"])


def test_histogram_is_cumulative_and_has_td_boundary() -> None:
    """ADR-0005 §3: T(T_d) = increase(bucket{le=T_d}) / increase(count)."""
    registry = promtext.Registry()
    observations = registry.histogram(
        "ktwin_observation_seconds",
        "per-update observation o (ADR-0005 Eq. 2)",
        ["twin_interface"],
        buckets=[0.05, 0.1, 0.2, 0.5, 1.0],
    )
    labels = {"twin_interface": "airq"}
    # Nine of ten observations are at or under the 0.2 s desired timeliness.
    for value in [0.01, 0.02, 0.05, 0.08, 0.1, 0.15, 0.19, 0.2, 0.02, 0.9]:
        observations.observe(value, labels)

    assert observations.count(labels) == 10.0
    assert observations.cumulative_count(0.2, labels) == 9.0
    # T computed the way the recording rule will compute it.
    assert observations.cumulative_count(0.2, labels) / observations.count(labels) == 0.9
    # Cumulative monotonicity, and +Inf catches everything.
    assert observations.cumulative_count(math.inf, labels) == 10.0
    assert observations.cumulative_count(0.05, labels) <= observations.cumulative_count(
        0.1, labels
    )

    payload = registry.render()
    assert 'ktwin_observation_seconds_bucket{twin_interface="airq",le="0.2"} 9.0' in payload
    assert 'ktwin_observation_seconds_bucket{twin_interface="airq",le="+Inf"} 10.0' in payload
    assert 'ktwin_observation_seconds_count{twin_interface="airq"} 10.0' in payload
    assert "# TYPE ktwin_observation_seconds histogram" in payload


def test_histogram_bound_rendering_matches_promql_matchers() -> None:
    assert promtext.format_bucket_bound(0.2) == "0.2"
    assert promtext.format_bucket_bound(1.0) == "1.0"
    assert promtext.format_bucket_bound(float("inf")) == "+Inf"


def test_histogram_rejects_bad_buckets() -> None:
    registry = promtext.Registry()
    with pytest.raises(ValueError):
        registry.histogram("h1", "h", (), buckets=[0.2, 0.1])
    with pytest.raises(ValueError):
        registry.histogram("h2", "h", (), buckets=[0.1, 0.1])
    with pytest.raises(ValueError):
        registry.histogram("h3", "h", (), buckets=[])
    with pytest.raises(ValueError):
        registry.histogram("h4", "h", (), buckets=[0.1, float("inf")])


def test_unknown_bucket_bound_is_an_error() -> None:
    registry = promtext.Registry()
    histogram = registry.histogram("h", "h", (), buckets=[0.1])
    histogram.observe(0.05)
    with pytest.raises(ValueError):
        histogram.cumulative_count(0.25)


# --------------------------------------------------------------------------- #
# httpsrv / httpclient
# --------------------------------------------------------------------------- #


def test_server_routes_and_healthz() -> None:
    def echo(request):  # type: ignore[no-untyped-def]
        return json_response({"seen": request.json(), "q": request.query_one("k")})

    with serve([Route("POST", "/ingest", echo)], host="127.0.0.1", port=0) as server:
        base = f"http://127.0.0.1:{server.port}"
        request = urllib.request.Request(
            f"{base}/ingest?k=v",
            data=b'{"a": 1}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            assert response.status == 200
            assert json.loads(response.read()) == {"seen": {"a": 1}, "q": "v"}
        with urllib.request.urlopen(f"{base}/healthz", timeout=5) as response:
            assert response.status == 200


def test_server_returns_404_and_survives_handler_errors() -> None:
    def boom(_request):  # type: ignore[no-untyped-def]
        raise RuntimeError("handler exploded")

    with serve([Route("GET", "/boom", boom)], host="127.0.0.1", port=0) as server:
        base = f"http://127.0.0.1:{server.port}"
        for path, expected in (("/nope", 404), ("/boom", 500)):
            try:
                with urllib.request.urlopen(f"{base}{path}", timeout=5) as response:
                    status = response.status
            except urllib.error.HTTPError as exc:
                status = exc.code
                # An HTTPError holds the response socket; close it so the strict
                # warning filter in pyproject.toml stays satisfiable.
                exc.close()
            assert status == expected
        # Still serving after the failure.
        with urllib.request.urlopen(f"{base}/healthz", timeout=5) as response:
            assert response.status == 200


def test_http_client_with_fake_transport() -> None:
    transport = FakeTransport(
        routes={
            "GET /api/v1/query": {"status": "success", "data": {"result": []}},
            "PATCH /apis/ktwin.io": (200, b'{"ok": true}'),
        }
    )
    client = HttpClient("http://prom:9090", transport=transport, retries=0)
    assert client.get_json("/api/v1/query", {"query": "up"})["status"] == "success"
    assert transport.calls_for("GET", "/api/v1/query")
    assert "query=up" in transport.calls[0][1]

    kube = HttpClient("https://kubernetes.default.svc", token="t", transport=transport, retries=0)
    kube.patch("/apis/ktwin.io/v1/x", {"spec": {}}, "application/merge-patch+json")
    assert transport.calls_for("PATCH", "/apis/ktwin.io")


def test_http_client_sends_basic_auth_for_the_rabbitmq_management_api() -> None:
    """The RabbitMQ management API wants HTTP Basic, not a bearer token."""
    captured: dict[str, str] = {}

    def route(request):  # type: ignore[no-untyped-def]
        _method, _url, headers, _body = request
        captured.update(headers)
        return 200, {}, b'{"messages": 3}'

    transport = FakeTransport(routes={"GET /api/queues": route})
    client = HttpClient(
        "http://rabbit:15672", basic_auth=("guest", "s3cr3t"), transport=transport, retries=0
    )
    assert client.get_json("/api/queues/%2F/aq")["messages"] == 3

    expected = "Basic " + base64.b64encode(b"guest:s3cr3t").decode()
    assert captured["Authorization"] == expected
    # The credential must never reach the URL.
    assert "s3cr3t" not in transport.calls[0][1]


def test_http_client_rejects_two_authentication_schemes_at_once() -> None:
    with pytest.raises(ValueError):
        HttpClient("http://x", token="t", basic_auth=("u", "p"))
    with pytest.raises(ValueError):
        HttpClient("http://x", basic_auth=("only-one-part",))  # type: ignore[arg-type]


def test_http_error_does_not_carry_credentials() -> None:
    transport = FakeTransport(routes={"GET /denied": (403, b"forbidden")})
    client = HttpClient(
        "http://x", basic_auth=("guest", "s3cr3t"), transport=transport, retries=0
    )
    with pytest.raises(HttpError) as info:
        client.get_json("/denied")
    assert "s3cr3t" not in str(info.value)
    assert "guest" not in str(info.value)


def test_http_client_raises_on_4xx_and_retries_5xx() -> None:
    transport = FakeTransport(routes={"GET /bad": (404, b"nope")})
    client = HttpClient("http://x", transport=transport, retries=2, sleep=lambda _s: None)
    with pytest.raises(HttpError) as info:
        client.get_json("/bad")
    assert info.value.status == 404
    assert len(transport.calls_for("GET", "/bad")) == 1  # no retry on 404

    flaky = FakeTransport(routes={"GET /flaky": (503, b"later")})
    client = HttpClient("http://x", transport=flaky, retries=2, sleep=lambda _s: None)
    with pytest.raises(HttpError):
        client.get_json("/flaky")
    assert len(flaky.calls_for("GET", "/flaky")) == 3  # initial + 2 retries
