"""Tests for monitor.py's Prometheus / RabbitMQ / forecaster parsing.

Fixtures are realistic recorded-shaped JSON payloads written inline (no real
network — everything runs through
:class:`ktwin_common.httpclient.FakeTransport`), per the constraint that
every test in this repository runs offline.
"""

from __future__ import annotations

import pytest

from ktwin_common.httpclient import FakeTransport, HttpClient, HttpError
from ktwin_common.timeutil import FixedClock

from eac.knowledge import InterfaceState, InterfaceTargets, Knowledge, PolicyConfig
from eac.monitor import (
    ForecasterClient,
    ForecastSample,
    PrometheusClient,
    PrometheusQueryError,
    QueueSample,
    RabbitMqClient,
    collect_snapshot,
)

# --------------------------------------------------------------------------- #
# PrometheusClient
# --------------------------------------------------------------------------- #


def prom_client(routes: dict) -> PrometheusClient:
    transport = FakeTransport(routes=routes)
    return PrometheusClient(HttpClient("http://prometheus:9090", transport=transport))


def test_prometheus_parses_standard_vector_shape() -> None:
    payload = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [
                {"metric": {"twin_interface": "air-quality-sensor"}, "value": [1700000000, "0.93"]},
                {"metric": {"twin_interface": "streetlight"}, "value": [1700000000, "0.995"]},
            ],
        },
    }
    client = prom_client({"GET /api/v1/query": payload})
    result = client.odte_by_interface()
    assert result["air-quality-sensor"].value == pytest.approx(0.93)
    assert result["air-quality-sensor"].timestamp == pytest.approx(1700000000)
    assert result["streetlight"].value == pytest.approx(0.995)


def test_prometheus_handles_empty_result_vector() -> None:
    payload = {"status": "success", "data": {"resultType": "vector", "result": []}}
    client = prom_client({"GET /api/v1/query": payload})
    assert client.odte_by_interface() == {}


def test_prometheus_tolerates_missing_value_field() -> None:
    payload = {
        "status": "success",
        "data": {"resultType": "vector", "result": [{"metric": {"twin_interface": "x"}}]},
    }
    client = prom_client({"GET /api/v1/query": payload})
    result = client.odte_by_interface()
    assert result["x"].value is None
    assert result["x"].timestamp is None


def test_prometheus_tolerates_non_numeric_value() -> None:
    payload = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [{"metric": {"twin_interface": "x"}, "value": [1700000000, "NaN"]}],
        },
    }
    client = prom_client({"GET /api/v1/query": payload})
    result = client.odte_by_interface()
    assert result["x"].value is None
    # timestamp still parses even though the value did not.
    assert result["x"].timestamp == pytest.approx(1700000000)


def test_prometheus_tolerates_garbage_value_string() -> None:
    payload = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [{"metric": {"twin_interface": "x"}, "value": [1700000000, "not-a-number"]}],
        },
    }
    client = prom_client({"GET /api/v1/query": payload})
    result = client.odte_by_interface()
    assert result["x"].value is None


def test_prometheus_skips_samples_with_no_interface_label() -> None:
    payload = {
        "status": "success",
        "data": {"resultType": "vector", "result": [{"metric": {}, "value": [1700000000, "0.5"]}]},
    }
    client = prom_client({"GET /api/v1/query": payload})
    assert client.odte_by_interface() == {}


def test_prometheus_reduces_instances_to_the_weakest() -> None:
    """ktwin_odte is exported per twin instance. Campaign 1's EAC kept the
    last series per interface, here a healthy streetlight-010, and never saw
    streetlight-001's sustained breach (ADR-0008: weakest link)."""
    payload = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [
                {"metric": {"twin_interface": "streetlight", "twin_instance": "streetlight-001"},
                 "value": [1700000000, "0.2"]},
                {"metric": {"twin_interface": "streetlight", "twin_instance": "streetlight-002"},
                 "value": [1700000000, "NaN"]},
                {"metric": {"twin_interface": "streetlight", "twin_instance": "streetlight-010"},
                 "value": [1700000000, "1"]},
                {"metric": {"twin_interface": "device", "twin_instance": "device-001"},
                 "value": [1700000000, "0.97"]},
            ],
        },
    }
    client = prom_client({"GET /api/v1/query": payload})
    result = client.odte_by_interface()
    assert result["streetlight"].value == pytest.approx(0.2)
    assert result["device"].value == pytest.approx(0.97)


def test_prometheus_keeps_an_interface_with_only_non_numeric_samples_missing() -> None:
    payload = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [
                {"metric": {"twin_interface": "x", "twin_instance": "x-1"}, "value": [1700000000, "NaN"]},
                {"metric": {"twin_interface": "x", "twin_instance": "x-2"}, "value": [1700000001, "NaN"]},
            ],
        },
    }
    client = prom_client({"GET /api/v1/query": payload})
    assert client.odte_by_interface()["x"].value is None


def test_prometheus_queue_depth_reduces_to_the_deepest_queue() -> None:
    payload = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [
                {"metric": {"twin_interface": "x"}, "value": [1700000000, "3"]},
                {"metric": {"twin_interface": "x"}, "value": [1700000000, "40"]},
            ],
        },
    }
    client = prom_client({"GET /api/v1/query": payload})
    assert client.queue_depth_by_interface("ktwin_queue_depth")["x"].value == pytest.approx(40)


def test_prometheus_raises_on_non_success_status() -> None:
    payload = {"status": "error", "errorType": "bad_data", "error": "parse error"}
    client = prom_client({"GET /api/v1/query": payload})
    with pytest.raises(PrometheusQueryError):
        client.odte_by_interface()


def test_prometheus_propagates_http_error() -> None:
    transport = FakeTransport(routes={"GET /api/v1/query": (500, b"internal error")})
    client = PrometheusClient(HttpClient("http://prometheus:9090", transport=transport, retries=0))
    with pytest.raises(HttpError):
        client.odte_by_interface()


def test_prometheus_queries_carry_direction_and_metric_name() -> None:
    transport = FakeTransport(
        routes={"GET /api/v1/query": {"status": "success", "data": {"resultType": "vector", "result": []}}}
    )
    client = PrometheusClient(HttpClient("http://prometheus:9090", transport=transport))
    client.odte_by_interface(direction="pt_to_dt")
    client.timeliness_by_interface()
    client.queue_depth_by_interface("ktwin_queue_depth")
    queries = [call[1] for call in transport.calls]
    assert any("ktwin_odte" in q and "pt_to_dt" in q for q in queries)
    assert any("ktwin_timeliness" in q for q in queries)
    assert any("ktwin_queue_depth" in q for q in queries)


# --------------------------------------------------------------------------- #
# RabbitMqClient
# --------------------------------------------------------------------------- #


def test_rabbitmq_resolves_the_broker_uid_placeholder_against_the_live_queues() -> None:
    """Campaign 1's EAC config named queues with the bring-up laptop's broker
    UID, so on the measurement machine none of them existed."""
    listing = [
        {"name": "ktwin.ngsi-ld-city-device.70b9dbd3"},
        {"name": "ktwin.odte-collector-ngsi-ld-city-device.70b9dbd3"},
        {"name": "ktwin.ngsi-ld-city-device-extra.70b9dbd3.x"},
    ]
    transport = FakeTransport(routes={
        "GET /api/queues/%2F/ktwin.ngsi-ld-city-device.70b9dbd3": {"messages": 4, "messages_ready": 3},
        "GET /api/queues/%2F?columns=name": listing,
    })
    client = RabbitMqClient(HttpClient("http://rabbitmq:15672", transport=transport))
    assert client.resolve("/", "ktwin.ngsi-ld-city-device.{broker_uid}") == "ktwin.ngsi-ld-city-device.70b9dbd3"
    assert client.queue_stats("/", "ktwin.ngsi-ld-city-device.{broker_uid}").messages_ready == 3
    listing_calls = [c for c in transport.calls if "columns=name" in c[1]]
    assert len(listing_calls) == 1  # resolved once, then cached
    assert client.resolve("/", "plain-queue") == "plain-queue"


def test_rabbitmq_refuses_to_guess_an_ambiguous_or_missing_queue() -> None:
    listing = [{"name": "ktwin.x.uid-a"}, {"name": "ktwin.x.uid-b"}]
    transport = FakeTransport(routes={"GET /api/queues/%2F?columns=name": listing})
    client = RabbitMqClient(HttpClient("http://rabbitmq:15672", transport=transport))
    assert client.resolve("/", "ktwin.x.{broker_uid}") is None
    assert client.queue_stats("/", "ktwin.x.{broker_uid}").messages_ready is None
    assert client.resolve("/", "ktwin.absent.{broker_uid}") is None


def test_rabbitmq_parses_queue_stats() -> None:
    payload = {
        "messages": 42,
        "messages_ready": 40,
        "messages_unacknowledged": 2,
        "message_stats": {"publish_details": {"rate": 12.5}},
    }
    transport = FakeTransport(routes={"GET /api/queues/%2F/aq.dispatch": payload})
    client = RabbitMqClient(HttpClient("http://rabbitmq:15672", transport=transport))
    stats = client.queue_stats("/", "aq.dispatch")
    assert stats == QueueSample(messages=42, messages_ready=40, messages_unacknowledged=2, publish_rate=12.5)


def test_rabbitmq_handles_missing_message_stats() -> None:
    payload = {"messages": 0, "messages_ready": 0, "messages_unacknowledged": 0}
    transport = FakeTransport(routes={"GET /api/queues/": payload})
    client = RabbitMqClient(HttpClient("http://rabbitmq:15672", transport=transport))
    stats = client.queue_stats("/", "empty-queue")
    assert stats.publish_rate is None
    assert stats.messages == 0


def test_rabbitmq_handles_missing_fields_entirely() -> None:
    transport = FakeTransport(routes={"GET /api/queues/": {}})
    client = RabbitMqClient(HttpClient("http://rabbitmq:15672", transport=transport))
    stats = client.queue_stats("/", "q")
    assert stats == QueueSample(None, None, None, None)


def test_rabbitmq_non_numeric_publish_rate_becomes_none() -> None:
    payload = {"messages": 1, "message_stats": {"publish_details": {"rate": "NaN"}}}
    transport = FakeTransport(routes={"GET /api/queues/": payload})
    client = RabbitMqClient(HttpClient("http://rabbitmq:15672", transport=transport))
    stats = client.queue_stats("/", "q")
    assert stats.publish_rate is None


def test_rabbitmq_vhost_is_url_encoded() -> None:
    transport = FakeTransport(
        routes={"GET /api/queues/%2Fcustom/q": {"messages": 1, "messages_ready": 1, "messages_unacknowledged": 0}}
    )
    client = RabbitMqClient(HttpClient("http://rabbitmq:15672", transport=transport))
    stats = client.queue_stats("/custom", "q")
    assert stats.messages == 1


def test_rabbitmq_propagates_http_error() -> None:
    transport = FakeTransport(routes={"GET /api/queues/": (404, b"not found")})
    client = RabbitMqClient(HttpClient("http://rabbitmq:15672", transport=transport, retries=0))
    with pytest.raises(HttpError):
        client.queue_stats("/", "missing-queue")


# --------------------------------------------------------------------------- #
# ForecasterClient
# --------------------------------------------------------------------------- #


def test_forecaster_parses_forecast_payload() -> None:
    payload = {"value": 120.5, "lower": 90.0, "upper": 150.0, "horizon_seconds": 60}
    transport = FakeTransport(routes={"GET /forecast": payload})
    client = ForecasterClient(HttpClient("http://forecaster:8080", transport=transport))
    sample = client.forecast("air-quality-sensor")
    assert sample == ForecastSample(value=120.5, lower=90.0, upper=150.0, horizon_seconds=60.0)


def test_forecaster_handles_missing_fields() -> None:
    transport = FakeTransport(routes={"GET /forecast": {"value": 10.0}})
    client = ForecasterClient(HttpClient("http://forecaster:8080", transport=transport))
    sample = client.forecast()
    assert sample.value == 10.0
    assert sample.lower is None
    assert sample.upper is None


def test_forecaster_non_numeric_value_becomes_none() -> None:
    transport = FakeTransport(routes={"GET /forecast": {"value": "unavailable"}})
    client = ForecasterClient(HttpClient("http://forecaster:8080", transport=transport))
    sample = client.forecast()
    assert sample.value is None


def test_forecaster_propagates_http_error() -> None:
    transport = FakeTransport(routes={"GET /forecast": (503, b"unavailable")})
    client = ForecasterClient(HttpClient("http://forecaster:8080", transport=transport, retries=0))
    with pytest.raises(HttpError):
        client.forecast()


# --------------------------------------------------------------------------- #
# collect_snapshot orchestration
# --------------------------------------------------------------------------- #


def _knowledge_with_one_interface() -> Knowledge:
    targets = InterfaceTargets(
        interface="air-quality-sensor",
        odte_target=0.95,
        desired_timeliness_td=10.0,
        min_replicas=1,
        max_replicas=5,
        queue_name="aq.dispatch",
        queue_vhost="/",
    )
    return Knowledge(
        targets={targets.interface: targets},
        graph={targets.interface: []},
        state={targets.interface: InterfaceState(mode="serverless", replicas=1)},
        config=PolicyConfig(),
    )


def test_collect_snapshot_composes_all_three_sources() -> None:
    kn = _knowledge_with_one_interface()
    prom_transport = FakeTransport(
        routes={
            "GET /api/v1/query": {
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [{"metric": {"twin_interface": "air-quality-sensor"}, "value": [1000, "0.9"]}],
                },
            }
        }
    )
    rabbit_transport = FakeTransport(
        routes={
            "GET /api/queues/%2F/aq.dispatch": {
                "messages": 5,
                "messages_ready": 5,
                "messages_unacknowledged": 0,
                "message_stats": {"publish_details": {"rate": 2.0}},
            }
        }
    )
    forecast_transport = FakeTransport(routes={"GET /forecast": {"value": 3.0, "lower": 1.0, "upper": 5.0}})

    prom = PrometheusClient(HttpClient("http://prom:9090", transport=prom_transport))
    rabbit = RabbitMqClient(HttpClient("http://rabbit:15672", transport=rabbit_transport))
    forecaster = ForecasterClient(HttpClient("http://forecaster:8080", transport=forecast_transport))
    clock = FixedClock(current=500.0)

    snapshot = collect_snapshot(prom, rabbit, forecaster, kn, clock)

    assert snapshot.collected_at == 500.0
    obs = snapshot.interfaces["air-quality-sensor"]
    assert obs.odte.value == pytest.approx(0.9)
    assert obs.queue.messages_ready == 5
    assert obs.forecast.value == pytest.approx(3.0)


def test_collect_snapshot_isolates_a_failing_source() -> None:
    """A Prometheus outage must not stop RabbitMQ/forecaster data from reaching the snapshot."""
    kn = _knowledge_with_one_interface()
    prom_transport = FakeTransport(routes={"GET /api/v1/query": (500, b"boom")})
    rabbit_transport = FakeTransport(
        routes={
            "GET /api/queues/%2F/aq.dispatch": {
                "messages": 1,
                "messages_ready": 1,
                "messages_unacknowledged": 0,
            }
        }
    )
    prom = PrometheusClient(HttpClient("http://prom:9090", transport=prom_transport, retries=0))
    rabbit = RabbitMqClient(HttpClient("http://rabbit:15672", transport=rabbit_transport))
    clock = FixedClock(current=10.0)

    snapshot = collect_snapshot(prom, rabbit, None, kn, clock)

    obs = snapshot.interfaces["air-quality-sensor"]
    assert obs.odte.value is None  # Prometheus failure -> missing, not a crash
    assert obs.queue.messages_ready == 1  # RabbitMQ still came through


# --------------------------------------------------------------------------- #
# The RabbitMQ client builder in __main__ (authentication scheme)
# --------------------------------------------------------------------------- #


def test_rabbitmq_client_uses_basic_auth_from_the_environment(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Credentials come from env vars so they live in a Secret, not a ConfigMap."""
    from eac.__main__ import _rabbitmq_client

    monkeypatch.setenv("RMQ_USER", "guest")
    monkeypatch.setenv("RMQ_PASS", "s3cr3t")
    client = _rabbitmq_client(
        {
            "base_url": "http://rabbit:15672",
            "username_env": "RMQ_USER",
            "password_env": "RMQ_PASS",
        }
    )
    assert client.basic_auth == ("guest", "s3cr3t")
    assert client.token is None


def test_rabbitmq_client_accepts_literal_credentials_for_local_runs() -> None:
    from eac.__main__ import _rabbitmq_client

    client = _rabbitmq_client(
        {"base_url": "http://localhost:15672", "username": "guest", "password": "guest"}
    )
    assert client.basic_auth == ("guest", "guest")


def test_rabbitmq_client_rejects_half_a_credential(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from eac.__main__ import _rabbitmq_client

    monkeypatch.delenv("RMQ_PASS", raising=False)
    with pytest.raises(ValueError):
        _rabbitmq_client(
            {"base_url": "http://rabbit:15672", "username": "guest", "password_env": "RMQ_PASS"}
        )


def test_rabbitmq_client_falls_back_to_unauthenticated_with_a_warning(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """No credentials configured is allowed (a broker may permit anonymous access
    on a local testbed) but must be an explicit, logged choice."""
    from eac.__main__ import _rabbitmq_client

    monkeypatch.delenv("RABBITMQ_MANAGEMENT_USERNAME", raising=False)
    monkeypatch.delenv("RABBITMQ_MANAGEMENT_PASSWORD", raising=False)
    client = _rabbitmq_client({"base_url": "http://rabbit:15672"})
    assert client.basic_auth is None
    assert client.token is None


def test_rabbitmq_client_still_supports_a_bearer_token_for_oauth2_brokers() -> None:
    from eac.__main__ import _rabbitmq_client

    client = _rabbitmq_client({"base_url": "http://rabbit:15672", "token": "oauth-token"})
    assert client.token == "oauth-token"
    assert client.basic_auth is None


def test_forecaster_fallbacks_never_read_as_a_trusted_forecast() -> None:
    """Campaign 2 rehearsal, 05/10/2026: while the forecaster's burst guard
    was tripped it served the latest observation (58.8/s) with a zero-width
    band, the EAC's own band check passed by construction, and the
    predictive rule switched mid-burst on the present load."""
    from eac.analyse import _burst_guard

    tripped = {"value": 58.8, "lower": 58.8, "upper": 58.8, "horizon_seconds": 120,
               "model": "seasonal_naive", "burst_guard": {"state": "tripped", "reason": "outside band"}}
    insufficient = {"value": 58.8, "lower": 58.8, "upper": 58.8, "horizon_seconds": 120,
                    "model": "none (insufficient data)", "burst_guard": {"state": "armed", "reason": ""}}
    armed = {"value": 5.9, "lower": 4.0, "upper": 60.0, "horizon_seconds": 120,
             "model": "seasonal_naive", "burst_guard": {"state": "armed", "reason": ""}}

    class Queue:
        publish_rate = 58.8

    def sample(payload):
        transport = FakeTransport(routes={"GET /forecast": payload})
        return ForecasterClient(HttpClient("http://forecaster:8080", transport=transport)).forecast()

    assert sample(tripped).guard_tripped and _burst_guard(sample(tripped), Queue())
    assert sample(insufficient).value is None and not _burst_guard(sample(insufficient), Queue())
    assert not sample(armed).guard_tripped and not _burst_guard(sample(armed), Queue())


# --------------------------------------------------------------------------- #
# ADR-0039 Decision 3: exhaustion inputs from kube-state-metrics
# --------------------------------------------------------------------------- #


def test_exhaustion_queries_read_kube_state_metrics_scoped_to_the_namespace() -> None:
    client = PrometheusClient(HttpClient("http://prom:9090", transport=FakeTransport()), namespace="ktwin")
    ready = client.serverless_ready_pods_query()
    assert 'kube_deployment_status_replicas_ready{namespace="ktwin"}' in ready
    assert "group_left(label_serving_knative_dev_service) kube_deployment_labels" in ready
    assert "kube_pod_status_unschedulable" in client.unschedulable_pods_query()
    quota = client.quota_free_query("pods")
    assert 'kube_resourcequota{namespace="ktwin",resource=~"pods",type="hard"}' in quota
    assert "- ignoring(type) kube_resourcequota" in quota


def test_exhaustion_inputs_parse_per_interface_and_per_namespace() -> None:
    def vec(metric: dict, value: str) -> dict:
        return {"status": "success", "data": {"resultType": "vector", "result": [{"metric": metric, "value": [5, value]}]}}

    client = prom_client({
        "GET kube_deployment_status_replicas_ready": vec({"label_serving_knative_dev_service": "x"}, "20"),
        "GET kube_resourcequota": vec({"namespace": "ktwin"}, "0.125"),
    })
    assert client.serverless_ready_pods_by_interface()["x"].value == pytest.approx(20)
    assert client.quota_free_cpu_cores().value == pytest.approx(0.125)
    # A result without the namespace label (or no quota at all) is unavailable, not zero.
    assert prom_client({"GET kube_resourcequota": vec({}, "0")}).quota_free_pods().value is None


def test_collect_snapshot_leaves_exhaustion_unavailable_when_prometheus_fails() -> None:
    kn = _knowledge_with_one_interface()
    prom = PrometheusClient(HttpClient("http://prom:9090", transport=FakeTransport(
        routes={"GET /api/v1/query": (500, b"boom")}), retries=0))
    obs = collect_snapshot(prom, None, None, kn, FixedClock(current=10.0)).interfaces["air-quality-sensor"]
    assert obs.serverless_ready_pods.value is None and obs.unschedulable_pods.value is None
    assert obs.quota_free_cpu_cores.value is None and obs.quota_free_pods.value is None


def test_the_prometheus_queue_fallback_defaults_to_ready_plus_unacked() -> None:
    transport = FakeTransport(routes={"GET /api/v1/query": {"status": "success", "data": {"result": []}}})
    PrometheusClient(HttpClient("http://prom:9090", transport=transport)).queue_depth_by_interface()
    assert transport.calls[0][1].endswith("query=rabbitmq_queue_messages")
