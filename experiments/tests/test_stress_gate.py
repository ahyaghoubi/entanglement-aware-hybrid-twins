"""ADR-0040 Decision 6.2's reference-pilot gate (campaign.stress_gate)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

from ktwin_common.httpclient import FakeTransport, HttpClient

from campaign import stress_gate as sg

PROFILE = {"type": "staircase", "rate_is_load_only": True,
           "steps": [{"rate_hz": 5.9, "seconds": 300}, {"rate_hz": 29.4, "seconds": 1500},
                     {"rate_hz": 5.9, "seconds": 1500}]}


def test_longest_run_counts_consecutive_samples_only_inside_the_window() -> None:
    pts = [(t, 0.9) for t in range(0, 300, 15)] + [(300, 1.0)] + [(t, 0.5) for t in range(315, 400, 15)]
    assert sg.longest_run_below(pts, 0.95, start=0, end=1000) == 300.0  # 20 samples x 15 s
    assert sg.longest_run_below(pts, 0.95, start=320, end=1000) == 75.0
    assert sg.longest_run_below([(0, 0.99)], 0.95, start=0, end=10) == 0.0
    # A gap of more than one step breaks the run.
    assert sg.longest_run_below([(0, 0.1), (15, 0.1), (100, 0.1)], 0.95, start=0, end=200) == 30.0


def test_stress_window_is_the_highest_step() -> None:
    assert sg.stress_window(PROFILE, 3300.0, 1000.0) == (1300.0, 2800.0)


def test_within_td_query_uses_the_td_bucket() -> None:
    q = sg.within_td_query("ngsi-ld-city-device", 1.0)
    assert 'le="1.0"' in q or 'le="1"' in q
    assert 'twin_interface="ngsi-ld-city-device"' in q


def _prom(within: float, free: float) -> HttpClient:
    def route(request):
        query = parse_qs(urlparse(request[1]).query)["query"][0]
        value = free if "kube_resourcequota" in query else within
        data = {"resultType": "matrix", "result": [
            {"metric": {}, "values": [[1000 + 15 * i, str(value)] for i in range(221)]}]}
        return 200, {"content-type": "application/json"}, json.dumps({"status": "success", "data": data}).encode()
    return HttpClient("http://prom:9090", transport=FakeTransport(routes={"GET api/v1/": route}))


def _scenario():
    return SimpleNamespace(duration_seconds=3300, arrival_rate_profile=PROFILE,
                           generator={"queue": {"load_interfaces": [{"interface": "ngsi-ld-city-parkingspot"}]}})


def test_a_struggling_reference_with_a_full_quota_passes_the_gate() -> None:
    out = sg.evaluate_run(_prom(0.5, 0.1), {"run_id": "r", "start": 1000.0, "end": 4300.0}, _scenario(),
                          {"ngsi-ld-city-parkingspot": 2.0})
    assert out["pass"] and out["breached_twins"] == ["ngsi-ld-city-parkingspot"]


def test_a_coping_reference_fails_the_gate() -> None:
    out = sg.evaluate_run(_prom(0.99, 0.1), {"run_id": "r", "start": 1000.0, "end": 4300.0}, _scenario(),
                          {"ngsi-ld-city-parkingspot": 2.0})
    assert not out["pass"]


def test_no_quota_saturation_fails_the_gate() -> None:
    out = sg.evaluate_run(_prom(0.5, 1.0), {"run_id": "r", "start": 1000.0, "end": 4300.0}, _scenario(),
                          {"ngsi-ld-city-parkingspot": 2.0})
    assert not out["pass"] and out["breached_twins"]
