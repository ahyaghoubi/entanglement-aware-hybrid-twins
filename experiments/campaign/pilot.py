"""Campaign 2's capacity pilot (docs/campaign-2-plan.md §F; ADR-0029/0031).

Calibration, never a result and never named by a criterion. It runs the
staircase scenario (``smart-city-1n-capacity-pilot``) on fixed-replica arms
and vanilla only -- never the system under test, so nothing is tuned on it --
and summarises every staircase step from Prometheus: offered and completed
rate, completion latency, the loaded twin's backlog, desired replicas, and
the CPU of the loaded twin and the shared components. From that the author
reads one replica's capacity (the knee of under-provisioned) and checks the
pass conditions: the knees differ, the backlog is the loaded twin's own, the
shared components stay below their limits.

It runs as an ordinary user: it drives the publisher directly instead of
through the harness, whose generator slice needs root. Records go to
``--out`` (outside git), one JSON per run plus ``summary.json``.

    PYTHONPATH=src:experiments python3 -m campaign.pilot \\
        --kubeconfig ~/.kube/config --out ~/work/pilot --reps 1

Campaign 4 (ADR-0040 Decision 6): the loaded interfaces come from the
scenario (``generator.queue.load_interfaces``), so the device's calibration
is ``--scenario smart-city-1n-device-capacity-pilot`` (its knee read on the
device), and a rehearsal on a two-twin scenario records each loaded
interface's series and mode changes. A scenario's ``cpu_budget`` is applied
with the arm, as the harness does; a scenario with placeholders is refused.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Sequence

from ktwin_common.httpclient import HttpClient, HttpError

from harness import collect
from harness.matrix import ScenarioDef, load_scenarios, load_systems
from harness.run import _apply_system_arm, _drain_queues_before_run, _verify_mqtt_ingress
from harness.runner import SubprocessRunner

ROOT = Path(__file__).resolve().parents[2]
# The default loaded interface (campaigns 2 and 3). A scenario's own loaded
# interfaces come from loaded_profiles(); campaign 4 loads two (ADR-0040).
LOADED = "ngsi-ld-city-parkingspot"
NAMESPACE = "ktwin"


def loaded_profiles(scenario: ScenarioDef) -> list[tuple[str, dict]]:
    """``(interface, profile)`` per loaded interface, in declared order: the
    single ``load_interface`` with the scenario's profile, or each entry of
    ``generator.queue.load_interfaces`` (the first takes the scenario's)."""
    queue = scenario.generator.get("queue") or {}
    entries = queue.get("load_interfaces")
    if not entries:
        return [(queue.get("load_interface", LOADED), scenario.arrival_rate_profile)]
    return [
        (entry["interface"], scenario.arrival_rate_profile if index == 0 else entry["arrival_rate_profile"])
        for index, entry in enumerate(entries)
    ]


def step_windows(profile: dict, start: float) -> list[tuple[float, float, float]]:
    """``(rate_hz, step_start, step_end)`` per staircase step."""
    out, t = [], start
    for step in profile["steps"]:
        out.append((float(step["rate_hz"]), t, t + float(step["seconds"])))
        t += float(step["seconds"])
    return out


def _value(http: HttpClient, query: str, at: float) -> float | None:
    try:
        result = collect.query_range(http, query, at, at, step="15s")
    except (HttpError, ValueError):
        return None
    values = [v for v in result.values() if v == v]
    return max(values) if values else None


def _range_max(http: HttpClient, query: str, start: float, end: float) -> float | None:
    try:
        result = collect.query_range(http, query, start, end, step="15s")
    except (HttpError, ValueError):
        return None
    values = [v for v in result.values() if v == v]
    return max(values) if values else None


def _range_min(http: HttpClient, query: str, start: float, end: float) -> float | None:
    try:
        result = collect.query_range(http, query, start, end, step="15s")
    except (HttpError, ValueError):
        return None
    values = [v for v in result.values() if v == v]
    return min(values) if values else None


def summarise_step(http: HttpClient, rate: float, start: float, end: float, loaded: str = LOADED) -> dict[str, Any]:
    LOADED = loaded  # noqa: N806 (the queries below read the step's own loaded interface)
    w = f"{int(end - start)}s"
    sel = f'direction="pt_to_dt",twin_interface="{LOADED}"'
    loaded_queue = f'rabbitmq_detailed_queue_messages_ready{{queue=~"ktwin\\\\.{LOADED}\\\\..*"}}'
    return {
        "offered_rate_hz": rate,
        "completion_rate_hz": _value(http, f"sum(increase(ktwin_observation_seconds_count{{{sel}}}[{w}])) / {end - start}", end),
        "e2e_latency_ms_p50": _value(http, f"histogram_quantile(0.5, sum by (le) (increase(ktwin_observation_seconds_bucket{{{sel}}}[{w}]))) * 1000", end),
        "e2e_latency_ms_p95": _value(http, f"histogram_quantile(0.95, sum by (le) (increase(ktwin_observation_seconds_bucket{{{sel}}}[{w}]))) * 1000", end),
        "loaded_queue_ready_max": _range_max(http, f"max({loaded_queue})", start, end),
        "loaded_queue_ready_end": _value(http, f"max({loaded_queue})", end),
        "desired_replicas_max": _range_max(
            http, f'sum(kube_deployment_spec_replicas{{namespace="{NAMESPACE}",deployment=~"{LOADED}(-.*)?",'
                  f'deployment!~".*dispatcher.*"}})', start, end),
        "loaded_twin_cpu_cores": _value(
            http, f'sum(rate(container_cpu_usage_seconds_total{{namespace="{NAMESPACE}",pod=~"{LOADED}-.*",'
                  f'pod!~".*dispatcher.*"}}[{w}]))', end),
        "scylla_cpu_cores": _value(http, f'sum(rate(container_cpu_usage_seconds_total{{namespace="{NAMESPACE}",pod=~".*scylla.*"}}[{w}]))', end),
        "redis_cpu_cores": _value(http, f'sum(rate(container_cpu_usage_seconds_total{{namespace="{NAMESPACE}",pod=~".*redis.*"}}[{w}]))', end),
        "rabbitmq_cpu_cores": _value(http, f'sum(rate(container_cpu_usage_seconds_total{{namespace="{NAMESPACE}",pod=~"rabbitmq-server-.*"}}[{w}]))', end),
        "collector_queues_ready_max": _range_max(http, 'max(rabbitmq_detailed_queue_messages_ready{queue=~"ktwin\\\\.odte-collector-.*"})', start, end),
        "ingress_queue_ready_max": _range_max(http, 'max(rabbitmq_detailed_queue_messages_ready{queue="mqtt-dispatcher-queue"})', start, end),
        "other_queues_ready_max": _range_max(
            http, f'max(rabbitmq_detailed_queue_messages_ready{{queue!~"ktwin\\\\.({LOADED}|odte-collector-.*)\\\\..*",queue!="mqtt-dispatcher-queue"}})', start, end),
        "odte_weakest_instance_min": _range_min(http, f"min(ktwin_odte{{{sel}}})", start, end),
    }


def knee(steps: Sequence[dict[str, Any]], *, ratio: float = 0.95) -> float | None:
    """The first offered rate at which the twin completes less than ``ratio``
    of what it is offered or its backlog grows: one replica's capacity sits
    just below it."""
    for step in steps:
        done, offered = step.get("completion_rate_hz"), step["offered_rate_hz"]
        backlog = step.get("loaded_queue_ready_end") or 0.0
        if done is not None and (done < ratio * offered or backlog > 2 * offered):
            return offered
    return None


def knee_fields(steps_by_interface: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """A run record's step and knee fields. One loaded interface keeps
    campaign 2's ``steps`` and ``knee_offered_rate_hz`` (the device's
    calibration pilot is such a run); several add ``steps_by_interface`` and
    ``knee_by_interface``, with the first interface's in the old fields."""
    first = next(iter(steps_by_interface.values()), [])
    out: dict[str, Any] = {"steps": first, "knee_offered_rate_hz": knee(first) if first else None}
    if len(steps_by_interface) > 1:
        out["steps_by_interface"] = steps_by_interface
        out["knee_by_interface"] = {
            interface: knee(steps) if steps else None for interface, steps in steps_by_interface.items()
        }
    return out


# --rehearsal (campaign-2-plan.md section G): a functional check of the
# controllers on a reported scenario, never analysed. The series are stored
# raw for reading by hand; nothing here computes a criterion.
def interface_queries(loaded: str) -> dict[str, str]:
    """The rehearsal series that belong to one loaded interface."""
    LOADED = loaded  # noqa: N806
    return {
        "completion_rate_hz": f'sum(rate(ktwin_observation_seconds_count{{direction="pt_to_dt",twin_interface="{LOADED}"}}[1m]))',
        "e2e_latency_ms_p95": f'histogram_quantile(0.95, sum by (le) (rate(ktwin_observation_seconds_bucket{{direction="pt_to_dt",twin_interface="{LOADED}"}}[1m]))) * 1000',
        "odte_weakest_instance": f'min(ktwin_odte{{direction="pt_to_dt",twin_interface="{LOADED}"}})',
        "loaded_queue_ready": f'max(rabbitmq_detailed_queue_messages_ready{{queue=~"ktwin\\\\.{LOADED}\\\\..*"}})',
        "loaded_queue_unacked": f'max(rabbitmq_detailed_queue_messages_unacked{{queue=~"ktwin\\\\.{LOADED}\\\\..*"}})',
        "desired_replicas_by_deployment": f'sum by (deployment) (kube_deployment_spec_replicas{{namespace="{NAMESPACE}",deployment=~"{LOADED}(-.*)?",deployment!~".*dispatcher.*"}})',
        "ready_replicas_by_deployment": f'sum by (deployment) (kube_deployment_status_replicas_ready{{namespace="{NAMESPACE}",deployment=~"{LOADED}(-.*)?",deployment!~".*dispatcher.*"}})',
        "loaded_twin_cpu_cores": f'sum(rate(container_cpu_usage_seconds_total{{namespace="{NAMESPACE}",pod=~"{LOADED}-.*",pod!~".*dispatcher.*"}}[1m]))',
    }


SHARED_QUERIES = {
    # By kind, the label loop.py sets; "by (action)" collapsed every kind,
    # NoAction included, into one series (05/10/2026).
    "eac_actions_total": "sum by (kind) (eac_actions_total)",
    "eac_action_apply_failed_total": "sum(eac_action_apply_failed_total)",
    "eac_source_breach_total": "sum(eac_source_breach_total)",
    "eac_target_replicas": "max by (interface) (eac_target_replicas)",
    "eac_warm_floor": "max by (interface) (eac_warm_floor)",
    "forecaster_predictions_total": "sum(forecaster_predictions_total)",
    "forecaster_last_error": "max(forecaster_last_error)",
}


def rehearsal_queries(loaded: Sequence[str] = (LOADED,)) -> dict[str, str]:
    """Every rehearsal query. One loaded interface keeps campaign 2 and 3's
    series names; with several, each interface's series is named
    ``<series>@<interface>`` and the controller's shared series appear once."""
    out: dict[str, str] = {}
    for interface in loaded:
        for name, query in interface_queries(interface).items():
            out[name if len(loaded) == 1 else f"{name}@{interface}"] = query
    return {**out, **SHARED_QUERIES}


REHEARSAL_QUERIES = rehearsal_queries()


def rehearsal_series(http: HttpClient, start: float, end: float, loaded: Sequence[str] = (LOADED,)) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, query in rehearsal_queries(loaded).items():
        try:
            payload = http.get_json("api/v1/query_range", params={"query": query, "start": start, "end": end, "step": "15s"})
            out[name] = [{"metric": r.get("metric", {}), "values": r.get("values", [])}
                         for r in payload.get("data", {}).get("result", [])]
        except (HttpError, ValueError) as exc:
            out[name] = {"error": str(exc)}
    return out


class ModeWatcher(threading.Thread):
    """Every change of each loaded interface's requested and observed mode,
    with the host time it was first seen (5 s polling). With several loaded
    interfaces each change also names its ``interface``."""

    def __init__(self, interval: float = 5.0, interfaces: Sequence[str] = (LOADED,)) -> None:
        super().__init__(daemon=True)
        self.interval, self.changes, self._stop = interval, [], threading.Event()
        self.interfaces = tuple(interfaces)

    def run(self) -> None:
        last: dict[str, Any] = {}
        while not self._stop.is_set():
            for interface in self.interfaces:
                proc = subprocess.run(["kubectl", "-n", NAMESPACE, "get", "twininterface", interface, "-o", "json"],
                                      capture_output=True, text=True)
                if proc.returncode == 0:
                    item = json.loads(proc.stdout)
                    now = (item["spec"].get("executionMode"), (item.get("status") or {}).get("observedExecutionMode"))
                    if now != last.get(interface):
                        change = {"time": time.time(), "spec": now[0], "observed": now[1]}
                        if len(self.interfaces) > 1:
                            change["interface"] = interface
                        self.changes.append(change)
                        last[interface] = now
            self._stop.wait(self.interval)

    def stop(self) -> None:
        self._stop.set()


def _logs(component: str, since_seconds: int) -> str:
    proc = subprocess.run(["kubectl", "-n", NAMESPACE, "logs", f"deployment/{component}", f"--since={since_seconds}s"],
                          capture_output=True, text=True)
    return proc.stdout if proc.returncode == 0 else f"(no logs: {proc.stderr.strip()[-200:]})"


def run_publisher(scenario: str, host: str, port: int, seed: int, extra: Sequence[str] = ()) -> subprocess.CompletedProcess:
    argv = [sys.executable, str(ROOT / "experiments/configs/mqtt-replay/smart_city.py"), scenario,
            "--cadence", "experiments/scenarios/smart-city-cadence-c2.json",
            "--host", host, "--port", str(port), "--seed", str(seed), *extra]
    return subprocess.run(argv, capture_output=True, text=True, cwd=ROOT)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="campaign.pilot", description=__doc__.splitlines()[0])
    parser.add_argument("--kubeconfig", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--prometheus", default="http://127.0.0.1:19090")
    parser.add_argument("--scenario", default="smart-city-1n-capacity-pilot")
    parser.add_argument("--arms", default="under-provisioned,over-provisioned,ktwin-vanilla")
    parser.add_argument("--reps", type=int, default=1, help="ABBA blocks; each runs every arm twice")
    parser.add_argument("--lead-in", type=int, default=120)
    parser.add_argument("--seed", type=int, default=5102026)
    parser.add_argument("--rehearsal", action="store_true",
                        help="campaign-2-plan.md section G: record raw series, mode changes and controller logs")
    args = parser.parse_args(argv)

    os.environ["KUBECONFIG"] = os.path.expanduser(args.kubeconfig)
    from campaign.resume import resolve_endpoints  # noqa: E402 (needs KUBECONFIG)

    def kubectl(cmd: Sequence[str]) -> str:
        return subprocess.run(["kubectl", *cmd], capture_output=True, text=True, check=True).stdout

    _url, mqtt = resolve_endpoints(kubectl)
    host, port = mqtt.rsplit(":", 1)
    scenarios = load_scenarios(ROOT / "experiments/matrix/scenarios.json")
    systems = load_systems(ROOT / "experiments/matrix/systems.json")
    scenario = scenarios[args.scenario]
    if scenario.placeholders:
        parser.error(f"scenario {scenario.id!r} still has placeholder value(s) {list(scenario.placeholders)}; "
                     "run the calibration pilot and replace them first")
    loaded = loaded_profiles(scenario)
    interfaces = [interface for interface, _ in loaded]
    http = HttpClient(args.prometheus, timeout=60.0)
    runner = SubprocessRunner()
    arms = [a.strip() for a in args.arms.split(",") if a.strip()]
    args.out.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    for block in range(args.reps):
        # A rehearsal runs each arm once; the pilot runs ABBA blocks.
        for position, arm in enumerate(arms if args.rehearsal else arms + list(reversed(arms))):
            run_id = f"pilot-b{block}-p{position}-{arm}"
            print(f"=== {time.strftime('%H:%M:%S')} {run_id}", flush=True)
            # The scenario's budget, as the harness applies it (ADR-0040).
            _apply_system_arm(systems[arm], runner, cpu_budget=scenario.cpu_budget)
            gate = _drain_queues_before_run(runner, NAMESPACE)
            _verify_mqtt_ingress(runner, NAMESPACE)
            watcher = ModeWatcher(interfaces=interfaces) if args.rehearsal else None
            if watcher:
                watcher.start()
            lead_start = time.time()
            lead = run_publisher(args.scenario, host, int(port), args.seed, ["--lead-in", str(args.lead_in)])
            start = time.time()
            main_run = run_publisher(args.scenario, host, int(port), args.seed)
            end = time.time()
            time.sleep(45)  # let the last scrape and rule evaluation land
            if watcher:
                watcher.stop()
                record_extra = {
                    "rehearsal": True, "lead_in_start": lead_start,
                    "mode_changes": watcher.changes,
                    "series": rehearsal_series(http, lead_start, time.time(), interfaces),
                    "eac_log": _logs("eac", int(time.time() - lead_start) + 60),
                    "forecaster_log": _logs("forecaster", int(time.time() - lead_start) + 60),
                }
                steps_by_interface: dict[str, list[dict[str, Any]]] = {interface: [] for interface in interfaces}
            else:
                record_extra = {}
                steps_by_interface = {
                    interface: [summarise_step(http, r, s, e, interface) for r, s, e in step_windows(profile, start)]
                    for interface, profile in loaded
                }
            record = {
                "run_id": run_id, "arm": arm, "block": block, "start": start, "end": end,
                "lead_in_exit": lead.returncode, "publisher_exit": main_run.returncode,
                "publisher_stdout_tail": main_run.stdout[-800:], "publisher_stderr_tail": main_run.stderr[-800:],
                "pre_run_queue_gate": gate, **knee_fields(steps_by_interface), **record_extra,
            }
            (args.out / f"{run_id}.json").write_text(json.dumps(record, indent=2))
            results.append(record)
            print(f"    knee={record['knee_offered_rate_hz']} publisher_exit={main_run.returncode}", flush=True)
    summary = {
        arm: [r["knee_offered_rate_hz"] for r in results if r["arm"] == arm] for arm in arms
    }
    (args.out / "summary.json").write_text(json.dumps({"knees_by_arm": summary, "runs": len(results)}, indent=2))
    print(json.dumps(summary), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
