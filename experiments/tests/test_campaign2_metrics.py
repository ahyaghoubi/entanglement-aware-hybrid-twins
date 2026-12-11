"""Campaign 2's run-record metrics (harness.campaign2, ADR-0029): read from
what the twins did, with every unmeasured input omitted and named (ADR-0016)."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

from ktwin_common.httpclient import FakeTransport, HttpClient

from harness import campaign2
from harness.live import CollectionConfig
from harness.runner import DryRunRunner, ScriptedResponse

START, END = 1000.0, 1900.0


def _matrix(series: list[tuple[dict, list[tuple[float, float]]]]) -> bytes:
    return json.dumps({"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": labels, "values": [[t, str(v)] for t, v in points]} for labels, points in series
    ]}}).encode()


def _prometheus(answer) -> HttpClient:
    """``answer(query) -> list of (labels, points)`` decides every query."""
    def route(request):
        query = parse_qs(urlparse(request[1]).query)["query"][0]
        return 200, {"content-type": "application/json"}, _matrix(answer(query))
    return HttpClient("http://prom:9090", transport=FakeTransport(routes={"GET query_range": route}))


def test_published_lines_are_summed_per_interface_across_commands() -> None:
    out = ["PUBLISHED ngsi-ld-city-parkingspot 100\nPUBLISHED ngsi-ld-city-device 6\npub_succ(total): 106",
           "PUBLISHED ngsi-ld-city-parkingspot 20\n"]
    assert campaign2.parse_published(out) == {"ngsi-ld-city-parkingspot": 120, "ngsi-ld-city-device": 6}


def test_the_sample_at_the_onset_is_not_a_reaction() -> None:
    """Campaign 1 counted the sample AT the onset (pre-stimulus state) as a
    reaction at +0 s in 24 runs, because sample times are millisecond-rounded."""
    onset = 999.9996  # the sample at 1000.0 lands just AFTER it, inside the same step
    points = [(940.0, 2), (955.0, 2), (970.0, 2), (985.0, 2), (1000.0, 3), (1015.0, 3), (1030.0, 3)]
    outcome, seconds, _ = campaign2.reaction_from_replicas(points, onset=onset, horizon_seconds=120, step_seconds=15)
    # not +0.0 s from the 1000.0 sample: only samples a full step after the onset count
    assert outcome == "reacted" and seconds == round(1015.0 - onset, 3)


def test_a_count_still_moving_before_the_onset_is_not_assessable() -> None:
    points = [(940.0, 5), (955.0, 4), (970.0, 3), (985.0, 3), (1015.0, 4), (1030.0, 4)]
    outcome, seconds, detail = campaign2.reaction_from_replicas(points, onset=1000.0, horizon_seconds=120,
                                                                step_seconds=15)
    assert outcome == "not_assessable" and seconds is None and "not quiescent" in detail


def test_a_blip_is_not_a_reaction_and_no_reaction_is_censored() -> None:
    blip = [(940.0, 2), (955.0, 2), (970.0, 2), (985.0, 2), (1015.0, 3), (1030.0, 2), (1045.0, 2)]
    assert campaign2.reaction_from_replicas(blip, onset=1000.0, horizon_seconds=60, step_seconds=15)[0] == "censored"
    down = [(940.0, 2), (955.0, 2), (970.0, 2), (985.0, 2), (1015.0, 1), (1030.0, 1)]
    outcome, seconds, _ = campaign2.reaction_from_replicas(down, onset=1000.0, horizon_seconds=60, step_seconds=15)
    assert outcome == "censored" and seconds is None  # a scale-in is not the scale-out a stimulus calls for


def test_a_held_peak_is_not_settled_and_a_long_steady_count_is() -> None:
    # Deviation 4 (25/10/2026): Knative's 5 m scale-down-delay held a
    # pre-window scale-up into the quiescence window. A count unchanged for
    # longer than that delay cannot still be a held peak.
    held = [(t, 20.0) for t in range(0, 300, 15)] + [(300.0, 10.0), (315.0, 10.0)]
    settled, detail = campaign2.replicas_settled(held, now=315.0, settle_seconds=300, step_seconds=15)
    assert not settled and "changed" in detail
    steady = [(t, 3.0) for t in range(0, 375, 15)]
    settled, detail = campaign2.replicas_settled(steady, now=360.0, settle_seconds=360, step_seconds=15)
    assert settled and "held at 3" in detail


def test_settling_needs_samples_across_the_whole_span() -> None:
    # A gap is not evidence of stability: neither a short history nor a
    # stale last sample settles.
    short = [(t, 1.0) for t in range(300, 375, 15)]
    assert not campaign2.replicas_settled(short, now=360.0, settle_seconds=360, step_seconds=15)[0]
    stale = [(t, 1.0) for t in range(0, 300, 15)]
    assert not campaign2.replicas_settled(stale, now=360.0, settle_seconds=360, step_seconds=15)[0]


def test_settle_and_reaction_read_the_same_observable() -> None:
    query = campaign2.desired_replicas_query("ktwin", ["b", "a"])
    assert query == ('sum(kube_deployment_spec_replicas{namespace="ktwin",'
                     'deployment=~"(a|b)(-.*)?",deployment!~".*dispatcher.*"})')


def test_out_of_band_writes_count_only_people_inside_the_window() -> None:
    objects = [{"metadata": {"managedFields": [
        {"manager": "manager", "time": "1970-01-01T00:16:50Z"},          # operator, inside
        {"manager": "eac", "time": "1970-01-01T00:17:00Z"},              # controller, inside
        {"manager": "kubectl-edit", "time": "1970-01-01T00:20:00Z"},     # a person, inside
        {"manager": "kubectl-patch", "time": "1970-01-01T00:10:00Z"},    # the harness, before the window
    ]}}]
    writes, seen = campaign2.count_out_of_band_writes(objects, window_start=START, window_end=END)
    assert writes == 1
    assert seen == {"manager": 1, "eac": 1, "kubectl-edit": 1}


def _answers(query: str):
    # Prometheus applies the query's `* 1000`; the fake answers in ms as it would.
    if "histogram_quantile(0.95" in query:
        return [({}, [(END, 240.0)])]
    if "histogram_quantile" in query:
        return [({}, [(END, 120.0)])]
    if query.startswith("sum(increase(ktwin_observation_seconds_count"):
        return [({}, [(END, 900.0)])]
    if "pod=~" in query:
        return [({}, [(END, 40.0)])]
    if "namespace=~" in query:
        return [({"namespace": "knative-serving"}, [(END, 25.0)]), ({"namespace": "keda"}, [(END, 5.0)])]
    if query.startswith("ktwin_odte"):
        return [
            ({"twin_interface": "ngsi-ld-city-parkingspot", "twin_instance": "p-1"}, [(START, 1.0), (END, 1.0)]),
            ({"twin_interface": "ngsi-ld-city-parkingspot", "twin_instance": "p-2"}, [(START, 0.5), (END, 1.0)]),
        ]
    if "rabbitmq_detailed_queue_messages_ready" in query:
        return [({"queue": "ktwin.ngsi-ld-city-parkingspot.uid"}, [(START, 3.0), (END, 40.0)])]
    if "kube_deployment_spec_replicas" in query:
        return [({}, [(1240.0, 1), (1255.0, 1), (1270.0, 1), (1285.0, 1), (1315.0, 2), (1330.0, 2)])]
    return []


def _collect(answer=_answers, runner=None, node_cpu=1200.0):
    config = CollectionConfig(odte_targets={"ngsi-ld-city-parkingspot": 0.95})
    return campaign2.collect_campaign2(
        _prometheus(answer), config, window_start=START, window_end=END,
        load_stdout=["PUBLISHED ngsi-ld-city-parkingspot 1000\n"], stimulus_onset_epoch=1300.0,
        reaction_horizon_seconds=150.0, node_cpu_seconds=node_cpu,
        runner=runner or DryRunRunner(scripts={"get twininterfaces": ScriptedResponse(stdout='{"items": []}')}),
        intervention_log_count=0.0,
    )


def test_a_full_collection_reads_every_metric_from_the_twins() -> None:
    scalars, extras = _collect()
    assert scalars["e2e_latency_ms_p95"].value == 240.0 and scalars["e2e_latency_ms_p50"].value == 120.0
    assert scalars["processed_rate_hz"].value == 1.0  # 900 completions / 900 s
    assert scalars["completion_ratio"].value == 0.9  # 900 / 1000 published
    assert scalars["twin_cpu_seconds"].value == 70.0  # 40 twin pods + 25 Knative + 5 KEDA
    assert scalars["twin_cpu_seconds_per_event"].value == round(70.0 / 900.0, 9)
    assert scalars["node_cpu_seconds"].value == 1200.0
    assert scalars["odte_ge_target_fraction_weakest_instance"].value == 0.5
    assert scalars["reaction_time_s"].value == 15.0 and scalars["reaction_censored"].value == 0.0
    assert scalars["manual_interventions"].value == 0.0
    assert extras["queue_depth_max_by_queue"] == {"ktwin.ngsi-ld-city-parkingspot.uid": 40.0}
    assert extras["platform_cpu_seconds_by_namespace"] == {"knative-serving": 25.0, "keda": 5.0}


def test_twin_cpu_without_the_platform_namespaces_is_unavailable_not_partial() -> None:
    """The overheads that differ between arms live there; campaign 1's
    cost_proxy left them out and a partial sum would repeat that."""
    def no_platform(query):
        return [] if "namespace=~" in query else _answers(query)
    scalars, _ = _collect(answer=no_platform)
    assert not scalars["twin_cpu_seconds"].available
    assert scalars["twin_pod_cpu_seconds"].value == 40.0
    assert not scalars["twin_cpu_seconds_per_event"].available


def test_nothing_measured_is_never_a_number() -> None:
    scalars, _ = _collect(answer=lambda q: [], node_cpu=None)
    for name in ("e2e_latency_ms_p95", "processed_rate_hz", "completion_ratio", "twin_cpu_seconds",
                 "node_cpu_seconds", "odte_ge_target_fraction_weakest_instance", "reaction_time_s",
                 "reaction_censored"):
        assert not scalars[name].available, name
        assert scalars[name].value is None, name


def _with_eac(query: str):
    if query.startswith("max by (interface) (eac_execution_mode"):
        return [({"interface": "ngsi-ld-city-parkingspot"},
                 [(START, 0.0), (1100.0, 0.0), (1115.0, 1.0), (1130.0, 1.0), (1145.0, 1.0), (1160.0, 0.0)]),
                ({"interface": "ngsi-ld-city-device"}, [(START, 0.0), (END, 0.0)])]
    if query.startswith("sum by (kind) (increase(eac_actions_total"):
        return [({"kind": "NoAction"}, [(END, 118.6)]), ({"kind": "SwitchMode"}, [(END, 2.04)]),
                ({"kind": "SetWarmFloor"}, [(END, 0.97)])]
    return _answers(query)


def test_controller_actions_count_switches_both_ways_from_the_commanded_mode() -> None:
    """ADR-0036: campaign 2's records could not show whether the EAC acted."""
    scalars, extras = _collect(answer=_with_eac)
    assert scalars["eac_switches_to_microservice"].value == 1.0
    assert scalars["eac_switches_to_serverless"].value == 1.0
    assert scalars["eac_microservice_seconds"].value == 45.0  # three 15 s samples
    assert scalars["eac_actions"].value == 3.0  # NoAction excluded, increase() rounded
    assert extras["eac_mode_by_interface"]["ngsi-ld-city-device"]["to_microservice"] == 0
    assert extras["eac_actions_by_kind"]["SwitchMode"] == 2.04


def test_a_mode_held_from_before_the_window_is_not_a_switch() -> None:
    assert campaign2.mode_transitions([(0.0, 1.0), (15.0, 1.0), (30.0, 0.0)]) == (0, 1, 2)
    assert campaign2.mode_transitions([(0.0, float("nan")), (15.0, 0.0), (30.0, 1.0)]) == (1, 0, 1)


def test_an_arm_without_an_eac_has_no_controller_metrics_not_zero() -> None:
    scalars, _ = _collect()
    for name in ("eac_switches_to_microservice", "eac_switches_to_serverless",
                 "eac_microservice_seconds", "eac_actions"):
        assert not scalars[name].available and scalars[name].value is None, name
