"""The EAC reads back the serving mode each pass (07/11/2026).

Operator patch 0009 can abandon a switch after its cutover timeout: the old
form keeps serving while ``spec.executionMode`` still names the target. The
EAC used to assume its own SwitchMode took effect; these tests pin that it
now follows ``status.observedExecutionMode`` and realigns the spec once.
"""

from __future__ import annotations

from ktwin_common.httpclient import FakeTransport, HttpClient
from ktwin_common.timeutil import FixedClock

from eac.execute import K8sApiConfig, KubernetesExecutor, ModeStatus
from eac.knowledge import Knowledge
from eac.loop import Controller, EacRuntime
from eac.monitor import PrometheusClient
from eac.plan import SwitchMode

IFACE = "air-quality-sensor"
TI_PATH = "GET /apis/dtd.ktwin/v0/namespaces/ktwin/twininterfaces/air-quality-sensor"


def _config() -> dict:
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
        "policy": {},
    }


def _twin(spec_mode: str, observed: str, timed_out: bool) -> dict:
    conditions = []
    if timed_out:
        conditions.append({"type": "Cutover", "status": "False", "reason": "CutoverTimeout"})
    return {"spec": {"executionMode": spec_mode}, "status": {"observedExecutionMode": observed, "conditions": conditions}}


def _healthy_prometheus() -> PrometheusClient:
    payload = {
        "status": "success",
        "data": {"resultType": "vector", "result": [{"metric": {"twin_interface": IFACE}, "value": [1000, "0.99"]}]},
    }
    return PrometheusClient(HttpClient("http://prom:9090", transport=FakeTransport(routes={"GET /api/v1/query": payload})))


def test_read_mode_parses_spec_status_and_timeout() -> None:
    transport = FakeTransport(routes={TI_PATH: _twin("microservice", "serverless", True)})
    executor = KubernetesExecutor(HttpClient("https://k8s.local", transport=transport), K8sApiConfig(namespace="ktwin"))
    status = executor.read_mode(IFACE)
    assert status == ModeStatus(spec_mode="microservice", observed_mode="serverless", cutover_timed_out=True)


def test_matching_spec_and_status_sets_the_mode() -> None:
    kn = Knowledge.from_config(_config())
    kn.state[IFACE].mode = "serverless"
    assert kn.reconcile_mode(IFACE, ModeStatus("microservice", "microservice", False)) is None
    assert kn.state[IFACE].mode == "microservice"


def test_switch_in_progress_keeps_the_intent() -> None:
    kn = Knowledge.from_config(_config())
    kn.state[IFACE].mode = "microservice"
    assert kn.reconcile_mode(IFACE, ModeStatus("microservice", "serverless", False)) is None
    assert kn.state[IFACE].mode == "microservice"


def test_unknown_observed_mode_changes_nothing() -> None:
    kn = Knowledge.from_config(_config())
    kn.state[IFACE].mode = "microservice"
    assert kn.reconcile_mode(IFACE, ModeStatus("microservice", None, True)) is None
    assert kn.state[IFACE].mode == "microservice"


def test_timed_out_switch_returns_a_realigning_switch_back() -> None:
    kn = Knowledge.from_config(_config())
    kn.state[IFACE].mode = "microservice"
    kn.state[IFACE].warm_floor = 3
    action = kn.reconcile_mode(IFACE, ModeStatus("microservice", "serverless", True))
    assert isinstance(action, SwitchMode)
    assert (action.from_mode, action.to_mode, action.cutover_replicas) == ("microservice", "serverless", 3)
    assert "CutoverTimeout" in action.reason


def test_loop_realigns_spec_after_a_timeout_and_records_it_once() -> None:
    kn = Knowledge.from_config(_config())
    kn.state[IFACE].mode = "microservice"
    transport = FakeTransport(
        routes={
            TI_PATH: _twin("microservice", "serverless", True),
            "PATCH /apis/dtd.ktwin/v0/namespaces/ktwin/twininterfaces/air-quality-sensor": {},
        }
    )
    executor = KubernetesExecutor(HttpClient("https://k8s.local", transport=transport), K8sApiConfig(namespace="ktwin"))
    controller = Controller(
        EacRuntime(prometheus=_healthy_prometheus(), knowledge=kn, executor=executor, clock=FixedClock(current=1000.0))
    )

    actions = controller.reconcile_once()

    switches = [a for a in actions if isinstance(a, SwitchMode)]
    assert len(switches) == 1 and switches[0].to_mode == "serverless"
    assert kn.state[IFACE].mode == "serverless"
    assert controller.actions_total.get({"kind": "SwitchMode", "interface": IFACE}) == 1.0
    patches = transport.calls_for("PATCH", "twininterfaces")
    assert len(patches) == 1
    assert "fieldManager=eac" in patches[0][1]


def test_failed_read_back_is_logged_and_never_fatal() -> None:
    kn = Knowledge.from_config(_config())
    kn.state[IFACE].mode = "serverless"
    transport = FakeTransport(routes={TI_PATH: (500, b"{}")})
    executor = KubernetesExecutor(
        HttpClient("https://k8s.local", transport=transport, retries=0), K8sApiConfig(namespace="ktwin")
    )
    controller = Controller(
        EacRuntime(prometheus=_healthy_prometheus(), knowledge=kn, executor=executor, clock=FixedClock(current=1000.0))
    )
    controller.reconcile_once()  # must not raise
    assert kn.state[IFACE].mode == "serverless"
