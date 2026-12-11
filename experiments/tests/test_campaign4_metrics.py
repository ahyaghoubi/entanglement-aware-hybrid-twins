"""Campaign 4's run-record metrics (harness.campaign4; docs/campaign-4-findings.md
items 26 to 33, 46 to 48, 62, 64). Every metric is additive, and every input
that was not measured is omitted and named, never a number (ADR-0016)."""

from __future__ import annotations

import json
import math
from urllib.parse import parse_qs, urlparse

from ktwin_common.httpclient import FakeTransport, HttpClient

from harness import campaign4
from harness.live import CollectionConfig
from harness.matrix import SystemDef
from harness.runner import DryRunRunner, ScriptedResponse

START, END = 1000.0, 1900.0
GRID = [START + 15.0 * i for i in range(61)]
LOADED = "ngsi-ld-city-parkingspot"
DEVICE = "ngsi-ld-city-device"
PROFILE = {"type": "staircase", "rate_is_load_only": True,
           "steps": [{"rate_hz": 5.9, "seconds": 300}, {"rate_hz": 29.4, "seconds": 300},
                     {"rate_hz": 5.9, "seconds": 300}]}


def _prometheus(answer, *, fail: bool = False) -> HttpClient:
    """``answer(kind, query)`` with kind ``range`` or ``instant``. An instant
    query on a range selector (ending in ``]``) answers a matrix of raw
    samples, as Prometheus does; any other instant query a vector."""
    def route(request):
        if fail:
            return 400, {"content-type": "text/plain"}, b"bad query"
        url = urlparse(request[1])
        query = parse_qs(url.query)["query"][0]
        if url.path.endswith("query_range"):
            series = answer("range", query)
            data = {"resultType": "matrix", "result": [
                {"metric": labels, "values": [[t, str(v)] for t, v in points]} for labels, points in series]}
        elif query.rstrip().endswith("]"):
            series = answer("instant", query)
            data = {"resultType": "matrix", "result": [
                {"metric": labels, "values": [[t, str(v)] for t, v in points]} for labels, points in series]}
        else:
            series = answer("instant", query)
            data = {"resultType": "vector", "result": [
                {"metric": labels, "value": [points[-1][0], str(points[-1][1])]} for labels, points in series if points]}
        return 200, {"content-type": "application/json"}, json.dumps({"status": "success", "data": data}).encode()
    return HttpClient("http://prom:9090", transport=FakeTransport(routes={"GET api/v1/": route}))


def _grid(value: float) -> list[tuple[float, float]]:
    return [(t, value) for t in GRID]


PODS = {
    f"{LOADED}-00001-deployment-a": (LOADED, 900.0),    # before the window
    f"{LOADED}-00001-deployment-b": (LOADED, 1200.0),   # created and removed inside
    f"{LOADED}-7d9f-c": (LOADED, 1500.0),               # microservice form
    f"{DEVICE}-00001-deployment-x": (DEVICE, 950.0),
}


def _answers(kind: str, q: str):
    if kind == "range":
        if q.startswith("count(kube_pod_labels") or q.startswith("count(container_memory_working_set_bytes"):
            return [({}, _grid(1.0))]
        if q.startswith("sum by (iface)"):
            if 'resource="cpu"' in q:
                return [({"iface": LOADED}, _grid(0.5))]
            if 'resource="memory"' in q:
                return [({"iface": LOADED}, _grid(1e9))]
            if "container_memory_working_set_bytes" in q:
                return [({"iface": LOADED}, _grid(5e8))]
            if "kube_pod_status_ready" in q:
                return [({"iface": LOADED}, _grid(1.0))]
            return [({"iface": LOADED}, _grid(2.0)), ({"iface": DEVICE}, _grid(1.0))]
        if q.startswith("max by (queue) (rabbitmq_detailed_queue_messages_ready"):
            return [({"queue": f"ktwin.{LOADED}.uid"}, [(1000.0, 3.0), (1500.0, 40.0)]),
                    ({"queue": "mqtt-dispatcher-queue"}, [(1000.0, 1.0)])]
        if q.startswith("max by (queue) (rabbitmq_detailed_queue_messages_unacked"):
            return [({"queue": f"ktwin.{LOADED}.uid"}, [(1000.0, 0.0), (1500.0, 7.0)])]
        if q.startswith("sum(increase(ktwin_observation_seconds_count"):
            return [({}, [(END, 503.0)])]
        if q.startswith("sum by (le) (increase("):
            t = 1600.0
            return [({"le": "0.1"}, [(t, 50.0)]), ({"le": "0.2"}, [(t, 90.0)]), ({"le": "+Inf"}, [(t, 100.0)])]
        if q.startswith("ktwin_odte{"):
            return [({"twin_interface": LOADED, "twin_instance": "p-1"},
                     [(1000.0, 1.0), (1300.0, 1.0), (1450.0, 0.5), (1600.0, 1.0), (1800.0, 1.0)]),
                    ({"twin_interface": LOADED, "twin_instance": "p-2"}, [(1300.0, 0.9), (1500.0, 1.0)])]
        if q.startswith("kube_resourcequota"):
            return [({"resourcequota": "twins", "resource": "pods", "type": "hard"},
                     [(1000.0, 4.0), (1015.0, 4.0), (1030.0, 4.0)]),
                    ({"resourcequota": "twins", "resource": "pods", "type": "used"},
                     [(1000.0, 3.0), (1015.0, 4.0), (1030.0, 4.0)])]
        if q.startswith("sum by (deployment) (kube_deployment_spec_replicas"):
            return [({"deployment": f"{LOADED}-00001-deployment"}, [(1000.0, 1.0), (1300.0, 2.0)])]
        return []
    # instant
    if q.startswith("max by (namespace, pod, iface)"):
        return [({"namespace": "ktwin", "pod": pod, "iface": iface}, [(END, 1.0)]) for pod, (iface, _c) in PODS.items()]
    if q.startswith("max_over_time(kube_pod_created"):
        return [({"namespace": "ktwin", "pod": pod}, [(END, created)]) for pod, (_i, created) in PODS.items()]
    if q.startswith("kube_pod_status_ready{"):
        return [({"pod": f"{LOADED}-00001-deployment-b"}, [(1200.0, 0.0), (1215.0, 0.0), (1230.0, 1.0)]),
                ({"pod": f"{LOADED}-7d9f-c"}, [(1500.0, 0.0), (1515.0, 1.0)])]
    if q.startswith("container_cpu_usage_seconds_total{namespace=~"):
        return [({"namespace": "knative-serving", "pod": "activator-1"}, [(990.0, 0.0), (1890.0, 25.0)]),
                ({"namespace": "keda", "pod": "keda-operator-1"}, [(990.0, 0.0), (1890.0, 5.0)]),
                ({"namespace": "knative-eventing", "pod": "rabbitmq-broker-controller-1"}, [(990.0, 0.0), (1890.0, 3.0)])]
    if q.startswith("container_cpu_usage_seconds_total{"):
        return [
            ({"pod": f"{LOADED}-00001-deployment-a"}, [(700.0, 100.0), (990.0, 110.0), (1500.0, 150.0), (1890.0, 200.0)]),
            ({"pod": f"{LOADED}-00001-deployment-b"}, [(1215.0, 5.0), (1800.0, 20.0)]),
            ({"pod": f"{LOADED}-7d9f-c"}, [(1515.0, 3.0), (1600.0, 1.0), (1890.0, 4.0)]),
            ({"pod": f"{DEVICE}-00001-deployment-x"}, [(990.0, 0.0), (1890.0, 10.0)]),
            ({"pod": f"{LOADED}-dispatcher-q"}, [(990.0, 0.0), (1890.0, 4.0)]),
            ({"pod": "rabbitmq-server-0"}, [(990.0, 1000.0), (1890.0, 1090.0)]),
            ({"pod": "event-store-00001-deployment-z"}, [(990.0, 0.0), (1890.0, 5.0)]),
        ]
    loaded_count = [(990.0, 100.0), (1300.0, 160.0), (1600.0, 460.0), (1890.0, 560.0)]
    if q.startswith("ktwin_observation_seconds_bucket{") and 'le="2.0"' in q:
        return [({"twin_interface": LOADED}, [(990.0, 100.0), (1300.0, 150.0), (1600.0, 400.0), (1890.0, 500.0)])]
    if q.startswith("ktwin_observation_seconds_count{") and "twin_interface=" in q:
        return [({"twin_interface": LOADED}, loaded_count)]
    if q.startswith("ktwin_observation_seconds_count{"):
        return [({"twin_interface": LOADED}, loaded_count), ({"twin_interface": DEVICE}, [(1100.0, 3.0), (1890.0, 40.0)])]
    if q.startswith("eac_actions_total["):
        return [({"kind": "NoAction"}, [(990.0, 100.0), (1890.0, 160.0)]),
                ({"kind": "SwitchMode"}, [(1400.0, 1.0), (1890.0, 2.0)]),
                ({"kind": "SetWarmFloor"}, [(990.0, 1.0), (1890.0, 2.0)])]
    if q.startswith("kube_deployment_metadata_generation"):
        return [({"deployment": f"{LOADED}-dispatcher"}, [(990.0, 3.0), (1200.0, 4.0), (1500.0, 4.0)])]
    if q.startswith("max_over_time(kube_replicaset_created"):
        return [({"replicaset": f"{LOADED}-dispatcher-abc"}, [(END, 1200.0)]),
                ({"replicaset": f"{LOADED}-dispatcher-old"}, [(END, 500.0)])]
    return []


EVENTS = {"items": [
    {"count": 3, "lastTimestamp": "1970-01-01T00:20:00Z", "firstTimestamp": "1970-01-01T00:19:00Z",
     "involvedObject": {"name": f"{LOADED}-rs"}, "message": "exceeded quota: twins"},
    {"count": 9, "lastTimestamp": "1970-01-01T00:10:00Z", "involvedObject": {"name": "old"}},
]}
MANAGED = {"items": [{"kind": "Deployment", "metadata": {"name": LOADED, "managedFields": [
    {"manager": "k3s", "operation": "Update", "subresource": "status", "time": "1970-01-01T00:17:00Z"},
    {"manager": "k3s", "operation": "Update", "time": "1970-01-01T00:17:10Z"},
    {"manager": "eac", "operation": "Update", "time": "1970-01-01T00:18:00Z"},
    {"manager": "kubectl-patch", "operation": "Update", "subresource": "status", "time": "1970-01-01T00:18:30Z"},
    {"manager": "kubectl-edit", "operation": "Update", "time": "1970-01-01T00:20:00Z"},
    {"manager": "Python-urllib", "operation": "Update", "time": "1970-01-01T00:21:00Z"},
    {"manager": "kubectl-edit", "operation": "Update", "time": "1970-01-01T00:05:00Z"},
]}}]}


def _runner() -> DryRunRunner:
    return DryRunRunner(scripts={
        "get events": ScriptedResponse(stdout=json.dumps(EVENTS)),
        "--show-managed-fields": ScriptedResponse(stdout=json.dumps(MANAGED)),
    })


def _collect(answer=_answers, *, runner=None, td=None, fail=False, load_stdout=None):
    config = CollectionConfig(odte_targets={LOADED: 0.95})
    return campaign4.collect_campaign4(
        _prometheus(answer, fail=fail), config, window_start=START, window_end=END,
        load_stdout=load_stdout if load_stdout is not None else [f"PUBLISHED {LOADED} 500\n"],
        scenario_profile=PROFILE, scenario_duration_seconds=900.0, loaded_interface=LOADED,
        td_by_interface={LOADED: 2.0} if td is None else td, runner=runner, intervention_log_count=1.0,
        scaling_settings={"read_at_epoch_seconds": 999.0},
    )


# --------------------------------------------------------------------------- #
# Pure functions
# --------------------------------------------------------------------------- #


def test_counter_delta_uses_the_edge_samples_and_handles_resets_and_births() -> None:
    assert campaign4.counter_delta([(990.0, 10.0), (1500.0, 30.0), (1890.0, 50.0)], start=START, end=END) == (40.0, 0, False)
    # Born inside: its first value is all increment (item 46).
    assert campaign4.counter_delta([(1100.0, 2.0), (1890.0, 7.0)], start=START, end=END) == (7.0, 0, True)
    # A reset: 30 -> 5 counts 5, not -25.
    assert campaign4.counter_delta([(990.0, 10.0), (1200.0, 30.0), (1300.0, 5.0), (1890.0, 8.0)],
                                   start=START, end=END) == (28.0, 1, False)
    # Samples after the window are ignored; none inside is a measured zero.
    assert campaign4.counter_delta([(990.0, 10.0), (1950.0, 99.0)], start=START, end=END) == (0.0, 0, False)


def test_phases_follow_the_publishers_own_profile() -> None:
    stair = campaign4.profile_phases(PROFILE, 900.0)
    assert [(p["name"], p["start"], p["end"], p["stress"]) for p in stair] == [
        ("step0", 0.0, 300.0, False), ("step1", 300.0, 600.0, True), ("step2", 600.0, 900.0, False)]
    burst = campaign4.profile_phases({"type": "burst_ramp", "base_rate_hz": 5.9, "ramp_seconds": 60,
                                      "ramp_to_hz": 29.4, "hold_seconds": 90, "hold_rate_hz": 58.8, "cycles": 2,
                                      "first_onset_seconds": 300, "spacing_seconds": 420}, 1800.0)
    assert [p["name"] for p in burst if p["stress"]] == ["hold0", "hold1"]
    assert burst[2]["start"] == 360.0 and burst[2]["end"] == 450.0
    duty = campaign4.profile_phases({"type": "duty_cycle", "active_rate_hz": 5.9, "active_seconds": 60,
                                     "idle_seconds": 600, "first_onset_seconds": 120}, 1500.0)
    assert [p["name"] for p in duty if p["stress"]] == ["active0", "active1", "active2"]
    assert duty[0] == {"name": "idle_lead", "start": 0.0, "end": 120.0, "rate_hz": 0.0, "stress": False}
    assert campaign4.profile_phases({"type": "ramp", "start_rate_hz": 1, "end_rate_hz": 2}, 900.0) == [
        {"name": "whole", "start": 0.0, "end": 900.0, "rate_hz": None, "stress": True}]
    assert campaign4.profile_phases({"type": "staircase"}, 900.0)[0]["name"] == "whole"


def test_histogram_quantile_matches_prometheus_interpolation() -> None:
    buckets = {0.1: 50.0, 0.2: 90.0, math.inf: 100.0}
    assert campaign4.histogram_quantile(0.5, buckets) == 0.1
    assert abs(campaign4.histogram_quantile(0.7, buckets) - 0.15) < 1e-12
    assert campaign4.histogram_quantile(0.95, buckets) == 0.2  # rank in +Inf: highest finite bound
    assert campaign4.histogram_quantile(0.5, {0.1: 0.0, math.inf: 0.0}) is None
    assert campaign4.histogram_quantile(0.5, {}) is None


def test_the_one_selector_covers_both_forms_and_excludes_dispatchers() -> None:
    query = campaign4.twin_pod_map_query("ktwin", [LOADED, DEVICE], window="900s")
    assert "label_serving_knative_dev_service" in query and "label_ktwin_twin_interface" in query
    assert query.count('pod!~".*-dispatcher-.*"') == 2
    assert query.count("max_over_time(") == 2 and "[900s]" in query
    assert f"{DEVICE}|{LOADED}" in query
    assert "max_over_time" not in campaign4.twin_pod_map_query("ktwin", [LOADED])


def test_interventions_v4_exclude_k3s_and_status_writes_and_log_every_entry() -> None:
    count, raw = campaign4.count_out_of_band_writes_v4(MANAGED["items"], window_start=START, window_end=END)
    assert count == 2  # kubectl-edit and Python-urllib (the EAC until it writes as 'eac')
    verdicts = {(e["manager"], e["subresource"]): e["verdict"] for e in raw}
    assert verdicts[("k3s", "status")] == "excluded: status subresource"
    assert verdicts[("k3s", None)] == "excluded: automated manager"
    assert verdicts[("eac", None)] == "excluded: automated manager"
    assert verdicts[("kubectl-patch", "status")] == "excluded: status subresource"
    assert len(raw) == 6  # the entry before the window is not in it


def test_scaling_settings_are_read_and_credentials_dropped() -> None:
    listed = {"items": [
        {"kind": "Service", "metadata": {"name": LOADED}, "spec": {"template": {
            "metadata": {"annotations": {"autoscaling.knative.dev/target": "1",
                                         "autoscaling.knative.dev/max-scale": "20", "other": "x"}},
            "spec": {"containerConcurrency": 0}}}, "status": {"latestReadyRevisionName": f"{LOADED}-00001"}},
        {"kind": "Service", "metadata": {"name": "event-store"}, "spec": {}},
        {"kind": "Revision", "metadata": {"name": f"{LOADED}-00001",
                                          "labels": {"serving.knative.dev/service": LOADED},
                                          "annotations": {"autoscaling.knative.dev/min-scale": "2"}},
         "spec": {}, "status": {"conditions": [{"type": "Ready", "status": "True"}], "actualReplicas": 2}},
        {"kind": "ScaledObject", "metadata": {"name": LOADED}, "spec": {
            "scaleTargetRef": {"name": LOADED}, "minReplicaCount": 1, "maxReplicaCount": 8,
            "triggers": [{"type": "rabbitmq", "metadata": {"queueName": "q", "mode": "QueueLength", "value": "5",
                                                           "host": "amqp://user:pw@rabbit"}}]}},
    ]}
    runner = DryRunRunner(scripts={
        "revisions.serving.knative.dev": ScriptedResponse(stdout=json.dumps(listed)),
        "config-autoscaler": ScriptedResponse(stdout=json.dumps(
            {"data": {"container-concurrency-target-default": "100", "_example": "long"}})),
    })
    out = campaign4.read_scaling_settings(runner, namespace="ktwin", interfaces=[LOADED, DEVICE], now=999.0)
    assert out["knative_services"][LOADED]["template_annotations"] == {
        "autoscaling.knative.dev/target": "1", "autoscaling.knative.dev/max-scale": "20"}
    assert "event-store" not in out["knative_services"]
    assert out["revisions"][f"{LOADED}-00001"]["annotations"] == {"autoscaling.knative.dev/min-scale": "2"}
    trigger = out["scaled_objects"][LOADED]["triggers"][0]["metadata"]
    assert trigger == {"queueName": "q", "mode": "QueueLength", "value": "5"}
    assert out["scaled_objects"][LOADED]["max_replica_count"] == 8
    assert out["config_autoscaler"] == {"container-concurrency-target-default": "100"}
    assert out["errors"] == []


def test_scaling_settings_record_a_failed_read_instead_of_inventing_one() -> None:
    runner = DryRunRunner(scripts={"get": ScriptedResponse(returncode=1, stderr="forbidden")})
    out = campaign4.read_scaling_settings(runner, namespace="ktwin", interfaces=[LOADED], now=0.0)
    assert out["knative_services"] == {} and out["config_autoscaler"] is None
    assert len(out["errors"]) == 2


# --------------------------------------------------------------------------- #
# A full collection against a fake Prometheus
# --------------------------------------------------------------------------- #


def test_every_campaign4_metric_is_produced() -> None:
    scalars, _ = _collect(runner=_runner())
    assert set(campaign4.CAMPAIGN4_METRICS) <= set(scalars)


def test_cost_is_integrated_per_interface_and_in_total() -> None:
    scalars, extras = _collect(runner=_runner())
    assert scalars["twin_pod_seconds"].value == 61 * 15 * 3.0
    assert scalars["twin_pod_seconds_loaded"].value == 61 * 15 * 2.0
    assert scalars["twin_ready_pod_seconds_loaded"].value == 915.0
    assert scalars["twin_requested_cpu_core_seconds_loaded"].value == 457.5
    assert scalars["twin_requested_memory_gb_seconds_loaded"].value == 915.0
    assert scalars["twin_working_set_memory_gb_seconds_loaded"].value == 457.5
    assert extras["cost_by_interface"][DEVICE]["pod_seconds"] == 915.0
    # A twin with no pods while the source was scraped is a measured zero.
    assert extras["cost_by_interface"]["city-pole"]["pod_seconds"] == 0.0


def test_cost_without_kube_state_metrics_is_unavailable_not_zero() -> None:
    def no_ksm(kind, q):
        return [] if q.startswith("count(kube_pod_labels") else _answers(kind, q)
    scalars, _ = _collect(no_ksm, runner=_runner())
    for name in ("twin_pod_seconds", "twin_requested_cpu_core_seconds_loaded", "twin_ready_pod_seconds"):
        assert not scalars[name].available and scalars[name].value is None, name
    assert scalars["twin_working_set_memory_gb_seconds"].available  # cAdvisor was there


def test_requests_missing_for_existing_pods_is_unavailable() -> None:
    def no_requests(kind, q):
        return [] if "kube_pod_container_resource_requests" in q else _answers(kind, q)
    scalars, _ = _collect(no_requests, runner=_runner())
    assert not scalars["twin_requested_cpu_core_seconds"].available
    assert "no requested_cpu_core_seconds series" in scalars["twin_requested_cpu_core_seconds"].detail


def test_churn_counts_pods_created_and_removed_inside_the_window() -> None:
    scalars, extras = _collect(runner=_runner())
    assert scalars["pod_starts"].value == 2.0  # b and c; a and x were created before the window
    assert scalars["pod_starts_loaded"].value == 2.0
    assert extras["pod_starts_by_interface"][DEVICE] == 0
    assert scalars["cold_start_to_ready_time_unbiased"].value == 22.5  # median of 30 s and 15 s
    assert scalars["pod_starts_never_ready"].value == 0.0


def test_a_pod_never_ready_is_counted_apart_not_timed() -> None:
    def never(kind, q):
        return [] if q.startswith("kube_pod_status_ready{") else _answers(kind, q)
    scalars, _ = _collect(never, runner=_runner())
    assert scalars["pod_starts_never_ready"].value == 2.0
    assert not scalars["cold_start_to_ready_time_unbiased"].available


def test_cpu_from_raw_edges_with_broker_and_event_store() -> None:
    scalars, extras = _collect(runner=_runner())
    # a 90 (from its last pre-window sample), b 20 (born inside), c 7 (one
    # reset), device 10, dispatcher 4: the campaign 2 pod-name selector.
    assert scalars["twin_pod_cpu_seconds_raw_edges"].value == 131.0
    assert scalars["twin_cpu_seconds_raw_edges"].value == 161.0  # + knative-serving 25 + keda 5
    assert scalars["twin_cpu_seconds_with_broker_raw_edges"].value == 254.0  # + RabbitMQ 90 + knative-eventing 3
    assert scalars["rabbitmq_cpu_seconds"].value == 90.0
    assert scalars["event_store_cpu_seconds"].value == 5.0
    assert scalars["twin_cpu_seconds_loaded_raw_edges"].value == 117.0  # the one selector: no dispatcher
    assert extras["platform_cpu_seconds_by_component"]["ktwin:rabbitmq"] == 90.0
    assert extras["platform_cpu_seconds_by_component"]["ns:knative-eventing"] == 3.0


def test_queues_record_ready_and_unacked() -> None:
    scalars, extras = _collect(runner=_runner())
    assert scalars["loaded_queue_ready_max"].value == 40.0
    assert scalars["loaded_queue_unacked_max"].value == 7.0
    assert extras["queue_series"]["unacked"][f"ktwin.{LOADED}.uid"] == [[1000.0, 0.0], [1500.0, 7.0]]
    assert "mqtt-dispatcher-queue" in extras["queue_series"]["ready"]


def test_completions_from_raw_edges_beside_the_legacy_increase() -> None:
    scalars, _ = _collect(runner=_runner())
    assert scalars["completions_increase_legacy"].value == 503.0
    assert scalars["completions_raw_edges"].value == 500.0  # 460 loaded + 40 device, born inside
    assert scalars["completions_loaded_raw_edges"].value == 460.0
    assert scalars["processed_rate_hz_raw_edges"].value == round(500.0 / 900.0, 6)
    assert scalars["completion_ratio_raw_edges"].value == 0.92  # measured (loaded) only / 500 published


def test_eac_actions_count_a_kind_first_seen_inside_the_window() -> None:
    scalars, extras = _collect(runner=_runner())
    assert scalars["eac_actions_raw_edges"].value == 3.0  # SwitchMode 2 (born inside) + SetWarmFloor 1
    assert extras["eac_actions_by_kind_raw_edges"]["NoAction"] == 60.0


def test_h4_on_the_loaded_interface_in_the_stress_phase() -> None:
    scalars, extras = _collect(runner=_runner())
    assert scalars["odte_ge_target_fraction_loaded_stress"].value == 0.6  # 3 of 5 samples in 1300..1600
    assert scalars["odte_ge_target_fraction_loaded_stress_weakest_instance"].value == 0.5
    assert scalars["within_td_share_loaded_stress"].value == round(250.0 / 300.0, 6)
    assert scalars["within_td_per_published_loaded"].value == 0.8  # 400 within T_d / 500 published
    assert scalars["e2e_latency_ms_p50_loaded_stress"].value == 100.0
    assert scalars["e2e_latency_ms_p95_loaded_stress"].value == 200.0
    stress = [p for p in extras["phases"] if p["stress"]]
    assert [p["name"] for p in stress] == ["step1"]
    assert stress[0]["twin_cpu_seconds_loaded"] == 44.0  # a 40; b none; c born inside: 3, then a reset to 1
    assert stress[0]["within_td_share_loaded"] == round(250.0 / 300.0, 6)


def test_the_within_td_share_needs_a_td() -> None:
    scalars, _ = _collect(runner=_runner(), td={})
    assert not scalars["within_td_share_loaded_stress"].available
    assert "no T_d known" in scalars["within_td_share_loaded_stress"].detail


def test_quota_events_and_dispatcher_revisions() -> None:
    scalars, extras = _collect(runner=_runner())
    assert scalars["quota_saturated_seconds"].value == 30.0
    assert extras["resourcequota"]["twins/pods"]["samples_at_or_over_hard"] == 2
    assert scalars["failed_create_events"].value == 3.0
    assert extras["failed_create_events"][0]["message"] == "exceeded quota: twins"
    assert scalars["dispatcher_generation_changes"].value == 1.0
    assert scalars["dispatcher_replicasets_created"].value == 1.0


def test_interventions_v4_beside_the_legacy_count() -> None:
    scalars, extras = _collect(runner=_runner())
    assert scalars["manual_interventions_v4"].value == 3.0  # 2 writes + 1 logged
    assert len(extras["managed_fields_in_window"]) == 6
    assert "manual_interventions" not in scalars  # the legacy metric stays campaign2's


def test_per_run_series_and_settings_are_carried() -> None:
    _, extras = _collect(runner=_runner())
    series = extras["series"]
    assert series["desired_replicas_by_deployment"]["series"][0]["values"] == [[1000.0, 1.0], [1300.0, 2.0]]
    for key in ("ready_replicas_by_deployment", "knative_pods_by_interface", "eac_target_replicas",
                "eac_warm_floor", "loaded_queue_ready", "loaded_queue_unacked", "completion_rate_hz_loaded",
                "e2e_latency_ms_p95_loaded"):
        assert key in series and "query" in series[key], key
    assert extras["scaling_settings_at_window_start"] == {"read_at_epoch_seconds": 999.0}


def test_nothing_measured_is_never_a_number() -> None:
    scalars, _ = _collect(lambda kind, q: [], runner=None)
    for name in campaign4.CAMPAIGN4_METRICS:
        assert not scalars[name].available, name
        assert scalars[name].value is None, name


def test_a_failing_prometheus_is_unavailable_everywhere() -> None:
    scalars, extras = _collect(fail=True, runner=None)
    for name in campaign4.CAMPAIGN4_METRICS:
        assert scalars[name].value is None, name
    assert "error" in extras["series"]["eac_warm_floor"]


def test_the_harness_reads_td_from_the_arms_own_collector_config() -> None:
    from harness.run import _overlay_td_by_interface

    system = SystemDef(id="ours-rule", label="", role="sut", contingent=False, selects={
        "manifests": ["src/manifests/overlays/ours-rule/twin-interfaces.yaml"]})
    assert _overlay_td_by_interface(system)[LOADED] == 2.0
    assert _overlay_td_by_interface(SystemDef(id="x", label="", role="sut", contingent=False, selects={})) == {}


# --------------------------------------------------------------------------- #
# Several loaded interfaces (ADR-0040, 07/11/2026)
# --------------------------------------------------------------------------- #


class _TwoLoadedScenario:
    duration_seconds = 900
    arrival_rate_profile = PROFILE
    generator = {"queue": {"load_interfaces": [
        {"interface": LOADED, "work_ms": 15.0},
        {"interface": DEVICE, "work_ms": 15.0, "arrival_rate_profile": PROFILE},
    ]}}


def test_secondary_loaded_metrics_are_suffixed_and_the_weakest_is_the_minimum() -> None:
    primary, extras = _collect()
    config = CollectionConfig(odte_targets={LOADED: 0.95, DEVICE: 0.95})
    out = campaign4.collect_secondary_loaded(
        _prometheus(_answers), config, scenario=_TwoLoadedScenario(), primary_scalars=primary, extras=extras,
        window_start=START, window_end=END, load_stdout=[f"PUBLISHED {LOADED} 500\n", f"PUBLISHED {DEVICE} 500\n"],
        td_by_interface={LOADED: 2.0, DEVICE: 1.0},
    )
    assert any(name.endswith("__device") for name in out)
    assert not any(name.endswith("__parkingspot") for name in out)
    for metric in campaign4.WEAKEST_LOADED_METRICS:
        weakest = out[f"{metric}_weakest_loaded"]
        parts = [primary[metric].value, out.get(f"{metric}__device").value if f"{metric}__device" in out else None]
        if all(v is not None for v in parts):
            assert weakest.value == min(parts)
        else:
            assert weakest.value is None and weakest.source == "unavailable"
    assert set(extras["per_loaded_interface"]) == {LOADED, DEVICE}
    # Every name collected here is one the record writer asks for, or it is
    # dropped unwritten (campaign 4's first launch, deviation 6).
    assert set(out) <= set(campaign4.secondary_loaded_metric_names(_TwoLoadedScenario.generator))


def test_interface_suffix() -> None:
    assert campaign4.interface_suffix("ngsi-ld-city-device") == "device"
    assert campaign4.interface_suffix("ngsi-ld-city-parkingspot") == "parkingspot"
