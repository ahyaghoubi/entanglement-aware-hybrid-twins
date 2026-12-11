"""instance -> interface -> system aggregation (design.md "Aggregation").

Aggregation never *replaces* the per-instance figures: ADR-0005 models ODTE as
a product of factors in [0,1] with a deliberate "weakest-link" property (one
struggling instance should be visible, not smoothed into a healthy-looking
average). Two views are therefore always computed and both exposed:

- ``mean``: the unweighted arithmetic mean over instances (or interfaces).
  Not weighted by traffic volume/instance count differences between groups —
  a documented scope decision, not an oversight.
- ``minimum``: the weakest-link view — the worst value in the group.

Both are computed per direction (pt_to_dt / dt_to_pt), never mixed across
directions (ADR-0005 Eq. 12). The twin-graph relationships used for grouping
(``instance -> interface``, ``interface -> parent/system``) are loaded from
config (``CollectorConfig.instance_interface_map`` /
``interface_parent_map``), mirroring the real system's Redis-cached twin
graph, rather than inferred from event traffic.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

__all__ = [
    "AggregateResult",
    "aggregate_values",
    "group_instances_by_interface",
    "group_interfaces_by_system",
]

#: interfaces with no explicit entry in interface_parent_map fall into this
#: default system-level bucket.
DEFAULT_SYSTEM_NAME = "system"


@dataclass(frozen=True)
class AggregateResult:
    """The mean and weakest-link (min) view over a group of values.

    ``n`` counts only the non-``None`` inputs actually aggregated (a T that
    is ``None`` because a series has no observations yet is excluded, not
    treated as 0).
    """

    mean: float | None
    minimum: float | None
    n: int


def aggregate_values(values: Sequence[float | None]) -> AggregateResult:
    """Mean and min over the non-``None`` values; ``(None, None, 0)`` if all absent."""
    present = [value for value in values if value is not None]
    if not present:
        return AggregateResult(mean=None, minimum=None, n=0)
    return AggregateResult(mean=sum(present) / len(present), minimum=min(present), n=len(present))


def group_instances_by_interface(instance_interface_map: Mapping[str, str]) -> dict[str, list[str]]:
    """Invert the config's instance->interface map into interface->[instances]."""
    grouped: dict[str, list[str]] = {}
    for instance, interface in instance_interface_map.items():
        grouped.setdefault(interface, []).append(instance)
    for instances in grouped.values():
        instances.sort()
    return grouped


def group_interfaces_by_system(
    interface_parent_map: Mapping[str, str], all_interfaces: Sequence[str]
) -> dict[str, list[str]]:
    """Group interfaces into their configured parent "system"; default bucket otherwise."""
    grouped: dict[str, list[str]] = {}
    for interface in all_interfaces:
        system = interface_parent_map.get(interface, DEFAULT_SYSTEM_NAME)
        grouped.setdefault(system, []).append(interface)
    for interfaces in grouped.values():
        interfaces.sort()
    return grouped
