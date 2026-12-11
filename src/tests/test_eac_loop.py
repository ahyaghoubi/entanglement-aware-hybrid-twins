"""End-to-end tests for the reconcile loop, and for both Executor implementations.

Two things are exercised here that the pure-policy tests cannot reach:
(1) that :meth:`eac.loop.Controller.reconcile_once` actually wires monitor ->
analyse -> plan -> execute -> knowledge together correctly against
FakeTransport-backed clients, and (2) that :class:`eac.execute.KubernetesExecutor`
produces the exact merge-patch URL and body ADR-0004 calls for.
"""

from __future__ import annotations

import json

import pytest

from ktwin_common.httpclient import FakeTransport, HttpClient, HttpError
from ktwin_common.timeutil import FixedClock

from eac.execute import DryRunExecutor, K8sApiConfig, KubernetesExecutor
from eac.knowledge import Knowledge
from eac.loop import Controller, EacRuntime
from eac.monitor import ForecasterClient, PrometheusClient, RabbitMqClient
from eac.plan import NoAction, SetPlacement, SetReplicas, SetWarmFloor, SwitchMode

IFACE = "air-quality-sensor"


def base_config(**policy_overrides: object) -> dict:
    return {
        "interfaces": {
            IFACE: {
                "odte_target": 0.95,
                "desired_timeliness_td": 10.0,
                "min_replicas": 1,
                "max_replicas": 5,
                "latency_critical": False,
                "allowed_modes": ["serverless", "microservice"],
                "queue_name": "aq.dispatch",
                "queue_vhost": "/",
            }
        },
        "policy": policy_overrides,
    }


def odte_payload(value: float) -> dict:
    return {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [{"metric": {"twin_interface": IFACE}, "value": [1000, str(value)]}],
        },
    }


def empty_vector() -> dict:
    return {"status": "success", "data": {"resultType": "vector", "result": []}}


# --------------------------------------------------------------------------- #
# reconcile_once end-to-end with DryRunExecutor
# --------------------------------------------------------------------------- #


def test_reconcile_once_scales_out_on_odte_breach_dry_run() -> None:
    kn = Knowledge.from_config(base_config())
    kn.state[IFACE].mode = "microservice"  # SetReplicas only fires in this mode -- see eac/plan.py
    prom_transport = FakeTransport(routes={"GET /api/v1/query": odte_payload(0.5)})
    rabbit_transport = FakeTransport(
        routes={
            "GET /api/queues/%2F/aq.dispatch": {
                "messages": 3,
                "messages_ready": 3,
                "messages_unacknowledged": 0,
            }
        }
    )
    prom = PrometheusClient(HttpClient("http://prom:9090", transport=prom_transport))
    rabbit = RabbitMqClient(HttpClient("http://rabbit:15672", transport=rabbit_transport))
    executor = DryRunExecutor()
    clock = FixedClock(current=1030.0)  # close to the fixture's value timestamp (1000) -> not stale

    controller = Controller(EacRuntime(prometheus=prom, knowledge=kn, executor=executor, clock=clock, rabbitmq=rabbit))
    actions = controller.reconcile_once()

    scale_actions = [a for a in actions if isinstance(a, SetReplicas)]
    assert len(scale_actions) == 1
    assert scale_actions[0].target_replicas == 2
    assert executor.calls == actions
    assert controller.reconciles_total.get() == 1.0
    assert controller.actions_total.get({"kind": "SetReplicas", "interface": IFACE}) == 1.0
    assert controller.reconcile_seconds.count() == 1.0


def test_reconcile_once_holds_state_on_stale_metrics() -> None:
    kn = Knowledge.from_config(base_config())
    prom_transport = FakeTransport(routes={"GET /api/v1/query": empty_vector()})
    prom = PrometheusClient(HttpClient("http://prom:9090", transport=prom_transport))
    executor = DryRunExecutor()
    clock = FixedClock(current=42.0)

    controller = Controller(EacRuntime(prometheus=prom, knowledge=kn, executor=executor, clock=clock))
    actions = controller.reconcile_once()

    assert len(actions) == 1
    assert isinstance(actions[0], NoAction)
    assert "stale" in actions[0].reason
    assert controller.stale_metrics_total.get({"interface": IFACE}) == 1.0


def test_reconcile_once_records_action_into_knowledge_for_next_tick_cooldown() -> None:
    kn = Knowledge.from_config(base_config())
    kn.state[IFACE].mode = "microservice"  # SetReplicas only fires in this mode -- see eac/plan.py
    prom_transport = FakeTransport(routes={"GET /api/v1/query": odte_payload(0.5)})
    prom = PrometheusClient(HttpClient("http://prom:9090", transport=prom_transport))
    executor = DryRunExecutor()
    clock = FixedClock(current=0.0)
    controller = Controller(EacRuntime(prometheus=prom, knowledge=kn, executor=executor, clock=clock))

    first = controller.reconcile_once()
    assert isinstance(first[0], SetReplicas)

    clock.advance(1.0)  # well inside the replica cool-down
    second = controller.reconcile_once()
    assert isinstance(second[0], NoAction)
    # DryRunExecutor records every action, including NoAction, so both
    # reconciles show up in .calls — but only the first one actually scaled.
    assert len(executor.calls) == 2
    assert sum(1 for call in executor.calls if isinstance(call, SetReplicas)) == 1
    assert kn.state[IFACE].replicas == 2


def test_reconcile_once_survives_executor_http_error_without_recording_the_action() -> None:
    """A live cluster caught a 404 here for real on 04/09/2026: at the time,
    plan.py's _rule_scale_out fired regardless of execution mode, so a
    still-serverless interface (no ScaledObject rendered yet) produced a
    SetReplicas action the executor's PATCH could only 404 on. FOUND AND
    FIXED 11/09/2026: that rule is now gated to microservice mode (see
    eac/plan.py's own comment; test_eac_policy.py has the direct regression
    test), so this exact scenario can no longer arise from plan()'s own
    decision-making. The 404-survival behaviour this test guards is still
    worth keeping regardless -- a microservice-mode interface can still hit
    a stale-ScaledObject 404 (e.g. a race right after a mode switch, before
    the operator finishes rendering it), so the state here is deliberately
    set to microservice to keep exercising that still-reachable case, not
    the no-longer-reachable serverless one. reconcile_once must not crash
    (the whole controller process used to), and must not record the failed
    action into Knowledge (it never actually took effect, so it must not
    start a cooldown/hysteresis timer for a change that never happened)."""
    kn = Knowledge.from_config(base_config())
    kn.state[IFACE].mode = "microservice"
    prom_transport = FakeTransport(routes={"GET /api/v1/query": odte_payload(0.5)})
    prom = PrometheusClient(HttpClient("http://prom:9090", transport=prom_transport))
    k8s_transport = FakeTransport(
        routes={"PATCH /scaledobjects/air-quality-sensor-scaledobject": (404, b'{"reason":"NotFound"}')}
    )
    executor = KubernetesExecutor(HttpClient("https://k8s.local", transport=k8s_transport, retries=0))
    clock = FixedClock(current=1030.0)

    controller = Controller(EacRuntime(prometheus=prom, knowledge=kn, executor=executor, clock=clock))
    actions = controller.reconcile_once()  # must not raise

    assert len(actions) == 1 and isinstance(actions[0], SetReplicas)
    assert actions[0].target_replicas == 2
    assert controller.action_apply_failed_total.get({"kind": "SetReplicas", "interface": IFACE}) == 1.0
    assert controller.actions_total.get({"kind": "SetReplicas", "interface": IFACE}) == 0.0  # never incremented
    assert kn.state[IFACE].replicas == 1  # unchanged from its seeded min_replicas -- the patch never applied
    assert controller.reconciles_total.get() == 1.0  # the reconcile pass itself still completed


def test_burst_guard_gauge_reflects_assessment() -> None:
    kn = Knowledge.from_config(base_config())
    prom_transport = FakeTransport(routes={"GET /api/v1/query": odte_payload(0.99)})
    rabbit_transport = FakeTransport(
        routes={
            "GET /api/queues/%2F/aq.dispatch": {
                "messages": 0,
                "messages_ready": 0,
                "messages_unacknowledged": 0,
                "message_stats": {"publish_details": {"rate": 500.0}},
            }
        }
    )
    forecast_transport = FakeTransport(routes={"GET /forecast": {"value": 500.0, "lower": 1.0, "upper": 10.0}})
    prom = PrometheusClient(HttpClient("http://prom:9090", transport=prom_transport))
    rabbit = RabbitMqClient(HttpClient("http://rabbit:15672", transport=rabbit_transport))
    forecaster = ForecasterClient(HttpClient("http://forecaster:8080", transport=forecast_transport))
    executor = DryRunExecutor()
    clock = FixedClock(current=0.0)

    controller = Controller(
        EacRuntime(prometheus=prom, knowledge=kn, executor=executor, clock=clock, rabbitmq=rabbit, forecaster=forecaster)
    )
    controller.reconcile_once()
    # observed publish rate (500) is far outside the forecast band [1, 10] -> guard active
    assert controller.burst_guard_active.get({"interface": IFACE}) == 1.0


def test_run_forever_stops_after_n_iterations_with_injected_sleep() -> None:
    kn = Knowledge.from_config(base_config())
    prom_transport = FakeTransport(routes={"GET /api/v1/query": odte_payload(0.99)})
    prom = PrometheusClient(HttpClient("http://prom:9090", transport=prom_transport))
    executor = DryRunExecutor()
    clock = FixedClock(current=0.0)
    controller = Controller(EacRuntime(prometheus=prom, knowledge=kn, executor=executor, clock=clock))

    sleeps: list[float] = []
    controller.run_forever(period_seconds=30.0, jitter_seconds=0.0, iterations=3, sleep=sleeps.append, rand=lambda: 0.0)

    assert controller.reconciles_total.get() == 3.0
    assert sleeps == [30.0, 30.0]  # no sleep after the last iteration


# --------------------------------------------------------------------------- #
# KubernetesExecutor: exact merge-patch URL/body
# --------------------------------------------------------------------------- #


def test_kubernetes_executor_switch_mode_patch() -> None:
    transport = FakeTransport(routes={"PATCH /apis/dtd.ktwin/v0/namespaces/default/twininterfaces/air-quality-sensor": {}})
    http = HttpClient("https://k8s.local", transport=transport)
    executor = KubernetesExecutor(http, K8sApiConfig(namespace="default"))

    action = SwitchMode(interface=IFACE, from_mode="serverless", to_mode="microservice", reason="test")
    executor.apply(action)

    assert len(transport.calls) == 1
    method, url, body = transport.calls[0]
    assert method == "PATCH"
    assert url == (
        "https://k8s.local/apis/dtd.ktwin/v0/namespaces/default/twininterfaces/air-quality-sensor?fieldManager=eac"
    )
    # ADR-0039 Decision 4: the cutover floor travels in the same patch as the mode.
    assert json.loads(body) == {"spec": {"executionMode": "microservice", "cutoverReplicas": 1}}


def test_kubernetes_executor_set_placement_patch() -> None:
    transport = FakeTransport(routes={"PATCH /twininterfaces/air-quality-sensor": {}})
    http = HttpClient("https://k8s.local", transport=transport)
    executor = KubernetesExecutor(http, K8sApiConfig(namespace="default"))

    action = SetPlacement(interface=IFACE, tier="edge", reason="test")
    executor.apply(action)

    method, url, body = transport.calls[0]
    assert url == (
        "https://k8s.local/apis/dtd.ktwin/v0/namespaces/default/twininterfaces/air-quality-sensor?fieldManager=eac"
    )
    assert json.loads(body) == {"spec": {"placementPolicy": {"tier": "edge"}}}


def test_kubernetes_executor_set_replicas_patch_targets_scaledobject() -> None:
    transport = FakeTransport(routes={"PATCH /scaledobjects/air-quality-sensor-scaledobject": {}})
    http = HttpClient("https://k8s.local", transport=transport)
    executor = KubernetesExecutor(http, K8sApiConfig(namespace="ktwin"))

    action = SetReplicas(interface=IFACE, target_replicas=4, reason="test")
    executor.apply(action)

    method, url, body = transport.calls[0]
    assert method == "PATCH"
    assert url == (
        "https://k8s.local/apis/keda.sh/v1alpha1/namespaces/ktwin/scaledobjects/"
        "air-quality-sensor-scaledobject?fieldManager=eac"
    )
    # The floor only: pinning min == max (campaign 1) stopped KEDA scaling above it.
    assert json.loads(body) == {"spec": {"minReplicaCount": 4}}


def test_kubernetes_executor_set_warm_floor_annotates_the_serving_revision() -> None:
    """ADR-0035: the floor goes on the latest ready Revision's own
    annotation, never the template, so Knative rolls no new revision."""
    transport = FakeTransport(routes={
        "GET /services/air-quality-sensor": {"status": {"latestReadyRevisionName": "air-quality-sensor-00003"}},
        "PATCH /revisions/air-quality-sensor-00003": {},
    })
    http = HttpClient("https://k8s.local", transport=transport)
    executor = KubernetesExecutor(http, K8sApiConfig(namespace="ktwin"))

    executor.apply(SetWarmFloor(interface=IFACE, min_scale=3, reason="test"))

    assert [c[0] for c in transport.calls] == ["GET", "PATCH"]
    assert transport.calls[0][1] == (
        "https://k8s.local/apis/serving.knative.dev/v1/namespaces/ktwin/services/air-quality-sensor"
    )
    method, url, body = transport.calls[1]
    assert url == (
        "https://k8s.local/apis/serving.knative.dev/v1/namespaces/ktwin/revisions/air-quality-sensor-00003"
        "?fieldManager=eac"
    )
    assert json.loads(body) == {"metadata": {"annotations": {"autoscaling.knative.dev/min-scale": "3"}}}


def test_kubernetes_executor_set_warm_floor_without_a_ready_revision_raises_http_error() -> None:
    """No serving revision (not ready, or switched away): loop.py skips an
    HttpError and records nothing, so no phantom floor."""
    transport = FakeTransport(routes={"GET /services/air-quality-sensor": {"status": {}}})
    executor = KubernetesExecutor(HttpClient("https://k8s.local", transport=transport), K8sApiConfig())
    with pytest.raises(HttpError):
        executor.apply(SetWarmFloor(interface=IFACE, min_scale=1, reason="test"))
    assert [c[0] for c in transport.calls] == ["GET"]


def test_kubernetes_executor_uses_merge_patch_content_type() -> None:
    captured: dict = {}

    def route(request: tuple) -> tuple:
        method, url, headers, body = request
        captured["headers"] = headers
        return 200, {"content-type": "application/json"}, b"{}"

    transport = FakeTransport(routes={"PATCH /twininterfaces/": route})
    http = HttpClient("https://k8s.local", transport=transport)
    executor = KubernetesExecutor(http)
    executor.apply(SwitchMode(interface=IFACE, from_mode="serverless", to_mode="microservice", reason="test"))

    assert captured["headers"]["Content-Type"] == "application/merge-patch+json"


def test_kubernetes_executor_no_action_makes_no_http_call() -> None:
    transport = FakeTransport(routes={})
    http = HttpClient("https://k8s.local", transport=transport)
    executor = KubernetesExecutor(http)
    executor.apply(NoAction(interface=IFACE, reason="nothing to do"))
    assert transport.calls == []


def test_kubernetes_executor_custom_resource_naming_hooks() -> None:
    transport = FakeTransport(routes={"PATCH /scaledobjects/custom-name": {}})
    http = HttpClient("https://k8s.local", transport=transport)
    executor = KubernetesExecutor(http, scaledobject_name=lambda interface: "custom-name")
    executor.apply(SetReplicas(interface=IFACE, target_replicas=1, reason="test"))
    assert transport.calls_for("PATCH", "custom-name")


# --------------------------------------------------------------------------- #
# DryRunExecutor
# --------------------------------------------------------------------------- #


def test_dry_run_executor_changes_nothing_but_records_every_action() -> None:
    executor = DryRunExecutor()
    actions = [
        SetReplicas(interface=IFACE, target_replicas=2, reason="a"),
        SwitchMode(interface=IFACE, from_mode="serverless", to_mode="microservice", reason="b"),
        SetPlacement(interface=IFACE, tier="edge", reason="c"),
        NoAction(interface=IFACE, reason="d"),
    ]
    for action in actions:
        executor.apply(action)
    assert executor.calls == actions


def test_a_source_side_breach_neither_starts_the_breach_timer_nor_acts() -> None:
    """ODTE below target while the control timeliness meets it and the queue
    is empty: the loop counts it as source-side and leaves breach_since unset,
    so no sustained-breach switch can follow (campaign 1's dropout case)."""
    kn = Knowledge.from_config(base_config())
    timeliness_ok = {
        "status": "success",
        "data": {"resultType": "vector", "result": [{"metric": {"twin_interface": IFACE}, "value": [1000, "1"]}]},
    }
    prom_transport = FakeTransport(routes={
        "GET /api/v1/query?query=min+by": timeliness_ok,  # the control-timeliness query
        "GET /api/v1/query": odte_payload(0.5),
    })
    rabbit_transport = FakeTransport(routes={
        "GET /api/queues/%2F/aq.dispatch": {"messages": 0, "messages_ready": 0, "messages_unacknowledged": 0},
    })
    prom = PrometheusClient(HttpClient("http://prom:9090", transport=prom_transport))
    rabbit = RabbitMqClient(HttpClient("http://rabbit:15672", transport=rabbit_transport))
    controller = Controller(EacRuntime(prometheus=prom, knowledge=kn, executor=DryRunExecutor(),
                                       clock=FixedClock(current=1030.0), rabbitmq=rabbit))
    actions = controller.reconcile_once()
    assert [a.kind for a in actions] == ["NoAction"] and actions[0].reason.startswith("source-side:")
    assert kn.state[IFACE].breach_since is None
    assert controller.source_breach_total.get({"interface": IFACE}) == 1.0
    queries = [call[1] for call in prom_transport.calls]
    assert any('le="10.0"' in q.replace("%3D", "=").replace("%22", '"') or "le%3D%2210.0%22" in q for q in queries)


def test_the_predictive_arm_feeds_the_forecaster_and_the_rule_arm_does_not() -> None:
    """Nothing fed the forecaster in campaign 1, so it never had a forecast."""
    from eac.monitor import ForecasterClient

    for forecast_enabled, expected_posts in ((True, 1), (False, 0)):
        kn = Knowledge.from_config(base_config(forecast_enabled=forecast_enabled))
        prom = PrometheusClient(HttpClient("http://prom:9090", transport=FakeTransport(
            routes={"GET /api/v1/query": odte_payload(0.97)})))
        rabbit = RabbitMqClient(HttpClient("http://rabbit:15672", transport=FakeTransport(routes={
            "GET /api/queues/%2F/aq.dispatch": {"messages": 0, "messages_ready": 0, "messages_unacknowledged": 0,
                                               "message_stats": {"publish_details": {"rate": 12.5}}}})))
        forecaster_transport = FakeTransport(routes={
            "POST /observations": (204, b""),
            "GET /forecast": {"value": None, "lower": None, "upper": None, "horizon_seconds": None},
        })
        forecaster = ForecasterClient(HttpClient("http://forecaster:8082", transport=forecaster_transport))
        controller = Controller(EacRuntime(prometheus=prom, knowledge=kn, executor=DryRunExecutor(),
                                           clock=FixedClock(current=1030.0), rabbitmq=rabbit, forecaster=forecaster))
        controller.reconcile_once()
        posts = [c for c in forecaster_transport.calls if c[0] == "POST"]
        assert len(posts) == expected_posts
        if posts:
            body = json.loads(posts[0][2])
            assert body["interface"] == IFACE and body["value"] == 12.5


def test_the_rule_arm_builds_no_forecaster_client() -> None:
    """With a forecaster configured but not deployed, every tick of the rule
    arm queried a Service that did not exist (smoke test, 05/10/2026)."""
    from eac.__main__ import _build_runtime

    for enabled, expect_client in ((False, False), (True, True)):
        config = base_config(forecast_enabled=enabled)
        config["prometheus"] = {"base_url": "http://prom:9090"}
        config["forecaster"] = {"base_url": "http://forecaster:8082"}
        runtime = _build_runtime(config, dry_run=True)
        assert (runtime.forecaster is not None) is expect_client


# --------------------------------------------------------------------------- #
# Campaign 4 (ADR-0039 Decisions 4 and 6)
# --------------------------------------------------------------------------- #


def test_switch_mode_patch_carries_the_cutover_floor_in_both_directions() -> None:
    transport = FakeTransport(routes={"PATCH /twininterfaces/air-quality-sensor": {}})
    executor = KubernetesExecutor(HttpClient("https://k8s.local", transport=transport), K8sApiConfig(namespace="ktwin"))
    executor.apply(SwitchMode(IFACE, "serverless", "microservice", "x", cutover_replicas=3))
    executor.apply(SwitchMode(IFACE, "microservice", "serverless", "y", cutover_replicas=2))
    bodies = [json.loads(call[2]) for call in transport.calls]
    assert bodies == [
        {"spec": {"executionMode": "microservice", "cutoverReplicas": 3}},
        {"spec": {"executionMode": "serverless", "cutoverReplicas": 2}},
    ]


def test_every_kubernetes_write_carries_field_manager_eac() -> None:
    transport = FakeTransport(routes={
        "GET /services/air-quality-sensor": {"status": {"latestReadyRevisionName": "air-quality-sensor-00001"}},
        "PATCH ": {},
    })
    executor = KubernetesExecutor(HttpClient("https://k8s.local", transport=transport), K8sApiConfig(namespace="ktwin"))
    for action in (
        SwitchMode(IFACE, "serverless", "microservice", "a", cutover_replicas=2),
        SetPlacement(IFACE, "edge", "b"),
        SetReplicas(IFACE, 2, "c"),
        SetWarmFloor(IFACE, 2, "d"),
    ):
        executor.apply(action)
    patches = [call[1] for call in transport.calls if call[0] == "PATCH"]
    assert len(patches) == 4
    assert all(url.endswith("?fieldManager=eac") for url in patches), patches


def test_every_action_counter_series_starts_at_zero() -> None:
    """Findings item 46: a series that first appears at 1 is its own
    baseline, so increase() missed the first action of each kind."""
    kn = Knowledge.from_config(base_config())
    prom = PrometheusClient(HttpClient("http://prom:9090", transport=FakeTransport(routes={})))
    controller = Controller(EacRuntime(prometheus=prom, knowledge=kn, executor=DryRunExecutor(),
                                       clock=FixedClock(current=0.0)))
    rendered = controller.registry.render()
    for kind in ("SetReplicas", "SetWarmFloor", "SwitchMode", "SetPlacement", "NoAction"):
        line = f'eac_actions_total{{interface="{IFACE}",kind="{kind}"}} 0.0'
        alt = f'eac_actions_total{{kind="{kind}",interface="{IFACE}"}} 0.0'
        assert line in rendered or alt in rendered, kind
        assert controller.action_apply_failed_total.get({"kind": kind, "interface": IFACE}) == 0.0
    assert controller.actions_total.get({"kind": "SwitchMode", "interface": IFACE}) == 0.0


def _vector(label: str, value: float, extra: dict | None = None) -> dict:
    metric = {label: IFACE} if label else {}
    metric.update(extra or {})
    return {"status": "success", "data": {"resultType": "vector", "result": [{"metric": metric, "value": [1000, str(value)]}]}}


def test_the_loop_switches_on_observed_exhaustion_and_logs_the_triggers(caplog) -> None:  # type: ignore[no-untyped-def]
    """End to end through monitor -> analyse -> plan -> execute: Knative at
    maxScale and the twin behind for two control periods switches, with the
    cutover floor and fieldManager in the one patch, and one structured log
    line carrying the values that triggered it."""
    import logging

    # The fixture samples carry a fixed timestamp; staleness is not under test here.
    config = base_config(forecast_enabled=False, staleness_seconds=10_000.0)
    config["interfaces"][IFACE]["capacity_hz"] = 14.7
    kn = Knowledge.from_config(config)
    prom_transport = FakeTransport(routes={
        "GET kube_deployment_status_replicas_ready": _vector("label_serving_knative_dev_service", 20.0),
        "GET kube_pod_status_unschedulable": _vector("", 0.0),
        "GET kube_resourcequota": _vector("", 0.0),
        "GET /api/v1/query?query=min+by": _vector("twin_interface", 0.4),  # control timeliness
        "GET /api/v1/query": odte_payload(0.5),
    })
    rabbit_transport = FakeTransport(routes={"GET /api/queues/%2F/aq.dispatch": {
        "messages": 400, "messages_ready": 0, "messages_unacknowledged": 400,
        "message_stats": {"publish_details": {"rate": 29.4}}}})
    k8s_transport = FakeTransport(routes={
        "GET /services/": {"status": {"latestReadyRevisionName": "air-quality-sensor-00001"}},
        "PATCH ": {},
    })
    clock = FixedClock(current=1000.0)
    controller = Controller(EacRuntime(
        prometheus=PrometheusClient(HttpClient("http://prom:9090", transport=prom_transport)),
        knowledge=kn,
        executor=KubernetesExecutor(HttpClient("https://k8s.local", transport=k8s_transport), K8sApiConfig()),
        clock=clock,
        rabbitmq=RabbitMqClient(HttpClient("http://rabbit:15672", transport=rabbit_transport)),
    ))
    switches = []
    with caplog.at_level(logging.INFO, logger="eac.loop"):
        for _ in range(9):  # 0..120 s at a 15 s period
            switches += [a for a in controller.reconcile_once() if isinstance(a, SwitchMode)]
            clock.advance(15.0)
    assert len(switches) == 1 and switches[0].cutover_replicas == 3
    mode_patches = [c for c in k8s_transport.calls if c[0] == "PATCH" and "/twininterfaces/" in c[1]]
    assert len(mode_patches) == 1
    assert mode_patches[0][1].endswith("?fieldManager=eac")
    assert json.loads(mode_patches[0][2]) == {"spec": {"executionMode": "microservice", "cutoverReplicas": 3}}
    assert controller.actions_total.get({"kind": "SwitchMode", "interface": IFACE}) == 1.0
    records = [r for r in caplog.records if r.getMessage() == "eac_action" and getattr(r, "kind", "") == "SwitchMode"]
    assert len(records) == 1
    record = records[0]
    assert record.interface == IFACE and record.time == 1120.0 and record.cutover_replicas == 3
    assert record.triggers["serverless_ready_pods"] == 20.0 and record.triggers["serverless_max_scale"] == 20
    assert record.triggers["backlog"] == 400 and record.triggers["serverless_exhausted"] is True
