"""ADR-0040 Decision 6.2: does the reference arm actually struggle under the budget?

Reads one or more reference-pilot records (``campaign.pilot --rehearsal``
output: ``run_id``, ``start``, ``end``) and Prometheus, and decides the
pre-declared gate for each run:

- on at least one loaded twin, the share of completions within that twin's
  T_d, over a trailing 60 s window sampled every 15 s, stays below the ODTE
  target (0.95) for at least 120 s continuously inside that twin's stress
  phase; and
- quota saturation is observed: at some sample inside the window the
  ``ktwin-twin`` budget's free CPU request is below one serverless pod
  (0.275 cores).

The gate passes when every run passes. It reads only the reference arm and
only these two things (ADR-0040: never a hybrid outcome). Prometheus keeps
six hours, so run this within six hours of the runs. Calibration-type
output: it decides whether campaign 4 goes ahead and is never a result.
Standard library only.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from ktwin_common.httpclient import HttpClient
from ktwin_common.promtext import format_bucket_bound

from harness.campaign4 import loaded_profiles, profile_phases
from harness.matrix import load_scenarios

ODTE_TARGET = 0.95
MIN_BREACH_SECONDS = 120.0
STEP_SECONDS = 15.0
SERVERLESS_POD_CORES = 0.275


def longest_run_below(points: Sequence[tuple[float, float]], threshold: float, *,
                      start: float, end: float, step: float = STEP_SECONDS) -> float:
    """Longest stretch, in seconds, of consecutive samples in [start, end]
    strictly below ``threshold``. A gap longer than one step breaks a run."""
    best = run = 0.0
    previous: float | None = None
    for t, v in sorted(points):
        if t < start or t > end:
            continue
        if v < threshold:
            if previous is not None and run > 0 and t - previous <= step * 1.5:
                run += t - previous
            else:
                run = step  # a single sample stands for one step
            best = max(best, run)
        else:
            run = 0.0
        previous = t
    return best


def stress_window(profile: Mapping[str, Any], duration: float, load_start: float) -> tuple[float, float]:
    phases = [p for p in profile_phases(profile, duration) if p["stress"]]
    if not phases:
        raise ValueError("profile has no stress phase")
    return load_start + min(p["start"] for p in phases), load_start + max(p["end"] for p in phases)


def _range(http: HttpClient, query: str, start: float, end: float) -> list[tuple[float, float]]:
    payload = http.get_json("api/v1/query_range", params={"query": query, "start": start, "end": end,
                                                         "step": f"{int(STEP_SECONDS)}s"})
    out: list[tuple[float, float]] = []
    for series in (payload.get("data") or {}).get("result", []):
        for t, v in series.get("values", []):
            try:
                value = float(v)
            except ValueError:
                continue
            if value == value:  # not NaN
                out.append((float(t), value))
    return out


def within_td_query(interface: str, td_seconds: float) -> str:
    sel = f'direction="pt_to_dt",twin_interface="{interface}"'
    le = format_bucket_bound(float(td_seconds))
    return (f'sum(rate(ktwin_observation_seconds_bucket{{{sel},le="{le}"}}[60s])) / '
            f'sum(rate(ktwin_observation_seconds_count{{{sel}}}[60s]))')


QUOTA_FREE_QUERY = (
    'min(kube_resourcequota{namespace="ktwin",resource="requests.cpu",type="hard"}'
    ' - ignoring(type) kube_resourcequota{namespace="ktwin",resource="requests.cpu",type="used"})'
)


def evaluate_run(http: HttpClient, record: Mapping[str, Any], scenario: Any,
                 td_by_interface: Mapping[str, float]) -> dict[str, Any]:
    start, end = float(record["start"]), float(record["end"])
    twins: dict[str, Any] = {}
    for interface, profile in loaded_profiles(scenario):
        s0, s1 = stress_window(profile, float(scenario.duration_seconds), start)
        series = _range(http, within_td_query(interface, td_by_interface[interface]), start, end)
        twins[interface] = {
            "stress_window": [s0, s1],
            "samples_in_stress": sum(1 for t, _ in series if s0 <= t <= s1),
            "longest_below_target_seconds": longest_run_below(series, ODTE_TARGET, start=s0, end=s1),
        }
    free = _range(http, QUOTA_FREE_QUERY, start, end)
    saturated = [t for t, v in free if v < SERVERLESS_POD_CORES]
    breached = [name for name, t in twins.items() if t["longest_below_target_seconds"] >= MIN_BREACH_SECONDS]
    return {
        "run_id": record.get("run_id"),
        "twins": twins,
        "quota_samples": len(free),
        "quota_saturated_samples": len(saturated),
        "breached_twins": breached,
        "pass": bool(breached) and bool(saturated),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="campaign.stress_gate", description=__doc__.splitlines()[0])
    parser.add_argument("records", nargs="+", type=Path)
    parser.add_argument("--scenario", default="smart-city-1n-shared-budget")
    parser.add_argument("--scenarios", type=Path, default=Path("experiments/matrix/scenarios.json"))
    parser.add_argument("--collector-config", type=Path,
                        default=Path("src/manifests/overlays/ktwin-vanilla/collector-config.json"))
    parser.add_argument("--prometheus", default="http://127.0.0.1:19090")
    args = parser.parse_args(argv)

    scenario = load_scenarios(args.scenarios)[args.scenario]
    td = {name: float(spec["desired_timeliness_td"])
          for name, spec in json.loads(args.collector_config.read_text())["interfaces"].items()}
    http = HttpClient(args.prometheus, timeout=60.0)
    runs = [evaluate_run(http, json.loads(p.read_text()), scenario, td) for p in args.records]
    verdict = {"gate": "pass" if runs and all(r["pass"] for r in runs) else "fail", "runs": runs,
               "rule": (f"per run: a loaded twin below {ODTE_TARGET} within-T_d share for >= "
                        f"{MIN_BREACH_SECONDS:.0f} s in its stress phase, and quota free < "
                        f"{SERVERLESS_POD_CORES} cores at some sample; every run must pass")}
    json.dump(verdict, sys.stdout, indent=2)
    print()
    return 0 if verdict["gate"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
