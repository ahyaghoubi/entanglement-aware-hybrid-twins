"""The ODTE Collector: a Knative Trigger sink exporting the ODTE metric.

Implements ADR-0005 ("ODTE formula resolved") exactly: the closed forms in
Eqs. (1)-(12) of Bellavista et al., IEEE OJCOMS 2024, as read from the
version-of-record PDF. See ``docs/decisions/ADR-0005-odte-formula-resolved.md``
and the "The ODTE metric, made concrete" section of ``docs/design.md``.

Runtime code is standard-library only (see ``src/README.md`` / project
constraints); this package depends only on ``ktwin_common``.

Modules
-------
config       Collector configuration (dataclasses, JSON loading, env overrides)
observation  Pure Eq. (2)/(7) observation maths
windows      Bounded sliding-window store + in-process T/R/A/ODTE computation
metrics      The Prometheus surface (histogram, gauges, counters)
aggregate    instance -> interface -> system aggregation (mean + weakest-link)
server       The Collector core + HTTP routes (Knative Trigger sink)
validation   The RQ1 synthetic-trace validation harness
"""

from __future__ import annotations

__all__ = [
    "aggregate",
    "config",
    "metrics",
    "observation",
    "server",
    "validation",
    "windows",
]

__version__ = "0.1.0"
