"""Energy measurement and attribution (docs/evaluation.md, 'Energy measurement').

Three distinct ground truths for distinct things, never conflated:

- **Wall-plug meter = whole-node truth.**
- **RAPL = CPU-domain truth**, root-only since Linux 5.10
  (CVE-2020-8694/PLATYPUS); on AMD it exposes package+core only, no DRAM
  domain.
- **IPMI = load-shape reference only** -- not a ground truth for attribution.

Attribution to a workload is a **CPU-time-proportional split from cgroup
accounting**, always labelled an estimate (this is the same estimator the
rewritten, post-2025 Kepler implements, per docs/evaluation.md -- agreement
with Kepler validates plumbing, not method). The primary sustainability
metric (H5) is **CPU-seconds per processed event**; Joules are secondary and
best-effort.

Every reader here degrades to ``available: false`` with a note when its
underlying interface is not present -- never a fabricated number (the
project-wide rule; see harness/__init__.py). The attribution maths are pure
functions, unit-tested directly against hand-computed values.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .runner import CommandRunner

__all__ = [
    "EnergyReading",
    "IdleActiveSplit",
    "cpu_seconds_per_event",
    "cpu_time_proportional_attribution",
    "idle_active_split",
    "read_ipmi",
    "read_rapl",
    "read_wall_plug_meter",
]


@dataclass(frozen=True)
class EnergyReading:
    source: str  # "wall_plug" | "rapl" | "ipmi"
    available: bool
    joules: float | None
    note: str


def read_wall_plug_meter(reader: Callable[[], float | None]) -> EnergyReading:
    """``reader`` returns a cumulative Joule reading from an external meter
    log, or ``None`` if no meter is attached. There is no standard
    programmatic interface for a USB/serial power meter, so the reader is
    fully injected; in this environment there is no meter, so ``reader``
    should always return ``None``."""
    value = reader()
    if value is None:
        return EnergyReading("wall_plug", False, None, "no wall-plug meter reachable in this environment")
    return EnergyReading("wall_plug", True, float(value), "whole-node truth")


def read_rapl(
    read_text: Callable[[str], str | None],
    *,
    is_root: Callable[[], bool],
    domain: str = "package",
    path: str = "/sys/class/powercap/intel-rapl:0/energy_uj",
) -> EnergyReading:
    """RAPL energy for ``domain`` (CPU-domain truth), read via powercap.

    Root-only since Linux 5.10 (CVE-2020-8694/PLATYPUS): never bind-mount
    powercap into a node container, read on the host as root. On AMD, only
    package+core domains exist (no DRAM domain) -- record CPU vendor
    alongside this reading in the environment manifest, not here.
    """
    if not is_root():
        return EnergyReading(
            "rapl", False, None,
            "not running as root; powercap/RAPL has been root-only since Linux 5.10 (CVE-2020-8694)",
        )
    text = read_text(path)
    if text is None:
        return EnergyReading("rapl", False, None, f"{path} not readable even as root")
    try:
        microjoules = float(text.strip())
    except ValueError:
        return EnergyReading("rapl", False, None, f"{path} content not numeric: {text!r}")
    return EnergyReading("rapl", True, microjoules / 1_000_000.0, f"CPU-domain truth ({domain})")


def read_ipmi(runner: CommandRunner) -> EnergyReading:
    """IPMI instantaneous power (load-shape reference only -- not a ground
    truth for attribution, per docs/evaluation.md)."""
    result = runner.run(["ipmitool", "dcmi", "power", "reading"], timeout=10.0)
    if result.returncode != 0:
        return EnergyReading("ipmi", False, None, "ipmitool not available/failed in this environment")
    import re

    match = re.search(r"Instantaneous power reading:\s*([\d.]+)\s*Watts", result.stdout)
    if match is None:
        return EnergyReading("ipmi", False, None, "ipmitool output not parseable")
    # IPMI reports power (W), not energy (J); callers integrate over the
    # sampling window themselves. Returning the raw watt reading as "joules"
    # would misrepresent a rate as a quantity, so this reader reports it via
    # the note instead and leaves joules unset -- available but not a Joule
    # figure, since docs/evaluation.md scopes IPMI to "load-shape reference".
    return EnergyReading("ipmi", True, None, f"load-shape reference only: {match.group(1)} W instantaneous")


def cpu_time_proportional_attribution(
    workload_cpu_seconds: float, total_cpu_seconds: float, total_joules: float
) -> float:
    """Attribute ``total_joules`` to one workload by its share of total CPU
    time. **An estimate** (label it as such downstream) -- the same
    CPU-time-proportional, active-only split the rewritten Kepler (v0.10+)
    implements.
    """
    if total_cpu_seconds <= 0:
        raise ValueError("total_cpu_seconds must be > 0")
    if workload_cpu_seconds < 0 or workload_cpu_seconds > total_cpu_seconds:
        raise ValueError("workload_cpu_seconds must be within [0, total_cpu_seconds]")
    if total_joules < 0:
        raise ValueError("total_joules must be >= 0")
    return total_joules * (workload_cpu_seconds / total_cpu_seconds)


@dataclass(frozen=True)
class IdleActiveSplit:
    idle_joules: float
    active_joules: float


def idle_active_split(total_joules: float, idle_power_watts: float, duration_s: float) -> IdleActiveSplit:
    """Split ``total_joules`` measured over ``duration_s`` into an idle
    component (from a recorded idle-power baseline) and the remainder,
    active, component -- clamped at zero so measurement noise below the
    idle baseline never reports negative active energy."""
    if duration_s <= 0:
        raise ValueError("duration_s must be > 0")
    if idle_power_watts < 0:
        raise ValueError("idle_power_watts must be >= 0")
    if total_joules < 0:
        raise ValueError("total_joules must be >= 0")
    idle_joules = idle_power_watts * duration_s
    active_joules = max(total_joules - idle_joules, 0.0)
    return IdleActiveSplit(idle_joules=idle_joules, active_joules=active_joules)


def cpu_seconds_per_event(cpu_seconds: float, events_processed: int) -> float:
    """The primary H5 sustainability metric."""
    if events_processed <= 0:
        raise ValueError("events_processed must be > 0")
    if cpu_seconds < 0:
        raise ValueError("cpu_seconds must be >= 0")
    return cpu_seconds / events_processed
