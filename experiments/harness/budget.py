"""Campaign 4's shared twin CPU budget, set by rule (ADR-0040 Decision 4).

The budget is the CPU request of every twin at the scenario's peak, sized at
the one utilisation target both forms share (rho* = 0.70, ADR-0038):

- each loaded twin: ``ceil(peak_hz / (capacity_hz x rho*))`` replicas;
- each other twin: one replica;
- plus one spare pod, for a cutover's dual-run window;

every pod counted with its full CPU request. It is never tuned on an outcome.

**Which pod request.** A serverless pod requests 250m for the twin plus
Knative's queue-proxy request (25m), 0.275 cores; a microservice pod requests
0.25. The budget counts every pod at the serverless request, the larger one.
Sizing with the microservice request would set the budget to fit the hybrid's
lighter pods, leaving the reference arm short by construction, a property of
the rule rather than of the execution form. Counting the larger request is
the edge node provisioned for its reference workload; the microservice form's
lighter pods then leave it a little slack (one 25m share per pod), which is
the cost the queue-proxy sidecar really adds and is reported as such.

The result is a Kubernetes CPU quantity in whole millicores (``"3025m"``),
rounded up, so a fractional millicore never makes the budget smaller than the
rule. Standard library only.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

__all__ = [
    "LoadedTwin",
    "RHO_STAR",
    "SERVERLESS_POD_REQUEST_CORES",
    "MICROSERVICE_POD_REQUEST_CORES",
    "budget_millicores",
    "cpu_budget",
    "peak_rate_hz",
    "replicas_for",
    "scenario_cpu_budget",
]

RHO_STAR = 0.70  # ADR-0038 Decision 1: Knative's default target utilisation
SERVERLESS_POD_REQUEST_CORES = 0.275  # 250m twin + 25m queue-proxy
MICROSERVICE_POD_REQUEST_CORES = 0.25  # 250m twin, no sidecar
UNLOADED_TWINS_SMART_CITY_1N = 4  # six Smart City interfaces, two loaded


@dataclass(frozen=True)
class LoadedTwin:
    interface: str
    peak_hz: float
    capacity_hz: float


def replicas_for(peak_hz: float, capacity_hz: float, *, rho_star: float = RHO_STAR) -> int:
    """``ceil(peak / (capacity x rho*))``, at least one."""
    if capacity_hz <= 0 or not 0 < rho_star <= 1 or peak_hz < 0:
        raise ValueError("capacity_hz and rho_star must be positive, rho_star at most 1, peak_hz non-negative")
    # Rounded to 9 places first so that an exact multiple computed in binary
    # floating point (e.g. 10.29 / (14.7 x 0.7)) does not gain a replica.
    return max(1, math.ceil(round(peak_hz / (capacity_hz * rho_star), 9)))


def budget_millicores(
    loaded: Sequence[LoadedTwin],
    *,
    unloaded_twins: int = UNLOADED_TWINS_SMART_CITY_1N,
    pod_request_cores: float = SERVERLESS_POD_REQUEST_CORES,
    spare_pods: int = 1,
    rho_star: float = RHO_STAR,
) -> int:
    if unloaded_twins < 0 or spare_pods < 0 or pod_request_cores <= 0:
        raise ValueError("unloaded_twins and spare_pods must be non-negative, pod_request_cores positive")
    pods = sum(replicas_for(t.peak_hz, t.capacity_hz, rho_star=rho_star) for t in loaded)
    pods += unloaded_twins + spare_pods
    # Integer millicores: 0.275 x 1000 is not exactly 275 in binary.
    return pods * round(pod_request_cores * 1000)


def cpu_budget(loaded: Sequence[LoadedTwin], **kwargs: Any) -> str:
    """The budget as a Kubernetes quantity, e.g. ``"3025m"``."""
    return f"{budget_millicores(loaded, **kwargs)}m"


def peak_rate_hz(profile: Mapping[str, Any]) -> float:
    """The largest per-second rate a publisher profile asks for."""
    kind = profile.get("type")
    if kind == "staircase":
        return max(float(step["rate_hz"]) for step in profile["steps"])
    if kind == "ramp":
        return max(float(profile["start_rate_hz"]), float(profile["end_rate_hz"]))
    if kind == "burst":
        return max(float(profile["baseline_rate_hz"]), float(profile["burst_rate_hz"]))
    if kind == "burst_ramp":
        return max(float(profile["base_rate_hz"]), float(profile["ramp_to_hz"]), float(profile["hold_rate_hz"]))
    if kind == "duty_cycle":
        return max(float(profile["active_rate_hz"]), float(profile.get("idle_rate_hz", 0.0)))
    raise ValueError(f"no peak rate for profile type {kind!r}")


def scenario_cpu_budget(scenario_profile: Mapping[str, Any], generator: Mapping[str, Any], **kwargs: Any) -> str:
    """Decision 4 applied to a scenario's own fields: each
    ``generator.queue.load_interfaces`` entry's ``capacity_hz`` and the peak
    of its profile (the first entry's is the scenario's)."""
    entries = ((generator or {}).get("queue") or {}).get("load_interfaces") or []
    if not entries:
        raise ValueError("the scenario declares no load_interfaces")
    loaded = []
    for index, entry in enumerate(entries):
        if "capacity_hz" not in entry:
            raise ValueError(f"loaded interface {entry['interface']!r} has no capacity_hz")
        profile = scenario_profile if index == 0 else entry["arrival_rate_profile"]
        loaded.append(LoadedTwin(entry["interface"], peak_rate_hz(profile), float(entry["capacity_hz"])))
    return cpu_budget(loaded, **kwargs)
