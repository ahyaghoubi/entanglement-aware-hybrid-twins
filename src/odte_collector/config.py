"""ODTE Collector configuration.

Runtime code is standard-library only, so configuration is plain dataclasses
loaded from JSON (a file path or an already-parsed mapping), with a small set
of environment-variable overrides for container deployment. See
``docs/design.md`` ("The ODTE metric, made concrete" -> "Per-twin targets")
and ADR-0005 for what each field means.

Validation performed here (deliberately fail-fast, at load time):
- ``desired_timeliness_td > 0`` and ``nominal_update_period > 0`` per interface.
- ``desired_timeliness_td`` (and, when DT->PT is enabled,
  ``action_desired_timeliness_td``) must be one of the configured
  ``histogram_buckets`` bounds. ADR-0005 §3's implementation trick only works
  if the twin's T_d is an *exact* Prometheus histogram bucket boundary; rather
  than silently injecting it, a missing T_d bucket is a configuration error
  the operator must fix explicitly.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from ktwin_common.timeutil import parse_duration

__all__ = [
    "CAMPAIGN4_LATENCY_EDGES",
    "DEFAULT_HISTOGRAM_BUCKETS",
    "DEFAULT_WINDOW_SECONDS",
    "CollectorConfig",
    "ConfigError",
    "TwinInterfaceConfig",
    "load_from_json",
]

# 5 minutes: ADR-0005 §3's default window (the paper's own running example).
DEFAULT_WINDOW_SECONDS = 300.0

# Campaign 4 (docs/campaign-4-findings.md item 30): the 0.1/0.2/0.5/1/2 s
# ladder left campaign 3's 8.56 latency ratio anywhere between about 2.5 and
# 10, because histogram_quantile interpolates linearly inside a bucket. These
# edges halve the widest gaps in the range the twins actually complete in.
# They are ADDED edges only: every earlier edge, and with it every T_d
# boundary ADR-0005 needs (validated below, not assumed), is kept, so
# le="<T_d>" selectors and the recording rules are unchanged. None of them
# is a T_d.
CAMPAIGN4_LATENCY_EDGES: tuple[float, ...] = (0.075, 0.15, 0.3, 0.75, 1.5, 3.0)

DEFAULT_HISTOGRAM_BUCKETS: tuple[float, ...] = (
    0.01,
    0.02,
    0.05,
    0.075,
    0.1,
    0.15,
    0.2,
    0.3,
    0.5,
    0.75,
    1.0,
    1.5,
    2.0,
    3.0,
    5.0,
    10.0,
    # Campaign 2 (ADR-0029): completion latency includes queueing, so a
    # backlog's tail would be capped at 10 s without these.
    30.0,
    60.0,
    120.0,
    300.0,
    600.0,
)

DEFAULT_EXEC_EXTENSION = "execmillis"
DEFAULT_ACTION_PHASE_EXTENSION = "actionphase"
DEFAULT_ACTION_ID_EXTENSION = "actionid"

_BUCKET_EPSILON = 1e-9


class ConfigError(ValueError):
    """Raised for invalid or inconsistent collector configuration."""


def _bucket_contains(bounds: tuple[float, ...], value: float) -> bool:
    return any(abs(value - bound) < _BUCKET_EPSILON for bound in bounds)


@dataclass(frozen=True)
class TwinInterfaceConfig:
    """Per-Twin-Interface configuration (design.md "Per-twin targets").

    ``desired_timeliness_td`` and ``nominal_update_period`` are both seconds.

    ``expected_actions_per_second`` is accepted and stored but is currently
    *informational only*: ADR-0005 Eq. (9) defines DT->PT reliability from
    measured counts (``a_completed / a_requested``), not from a configured
    expected rate, so this field is not consumed by ``windows.py``. It is
    kept in the schema for forward compatibility (e.g. a future sanity-check
    metric) and so operators can document the interface's action budget.
    """

    name: str
    desired_timeliness_td: float
    nominal_update_period: float
    enable_dt_to_pt: bool = False
    action_desired_timeliness_td: float | None = None
    expected_actions_per_second: float | None = None
    expected_heartbeats_per_second: float | None = None

    def __post_init__(self) -> None:
        if self.desired_timeliness_td <= 0:
            raise ConfigError(f"interface {self.name!r}: desired_timeliness_td must be > 0")
        if self.nominal_update_period <= 0:
            raise ConfigError(f"interface {self.name!r}: nominal_update_period must be > 0")
        if self.action_desired_timeliness_td is not None and self.action_desired_timeliness_td <= 0:
            raise ConfigError(f"interface {self.name!r}: action_desired_timeliness_td must be > 0")
        if self.enable_dt_to_pt:
            if self.expected_heartbeats_per_second is None or self.expected_heartbeats_per_second <= 0:
                raise ConfigError(
                    f"interface {self.name!r}: enable_dt_to_pt requires "
                    "expected_heartbeats_per_second > 0 (ADR-0005 Eq. 10)"
                )

    @property
    def action_td(self) -> float:
        """T_d used for DT->PT Eq. (8); falls back to the PT->DT T_d if unset.

        The published metric (Eq. 8) allows a *set* of per-action T_d values;
        this collector implements a single interface-level T_d for DT->PT
        (documented scope simplification — DT->PT is only built for the
        optional actuating showcase, design.md D4).
        """
        return (
            self.action_desired_timeliness_td
            if self.action_desired_timeliness_td is not None
            else self.desired_timeliness_td
        )

    @property
    def expected_update_rate_hz(self) -> float:
        """u_expected for Eq. (5): the nominal update rate, in Hz."""
        return 1.0 / self.nominal_update_period


@dataclass(frozen=True)
class CollectorConfig:
    """Top-level collector configuration."""

    window_seconds: float = DEFAULT_WINDOW_SECONDS
    listen_host: str = "0.0.0.0"
    listen_port: int = 8080
    interfaces: dict[str, TwinInterfaceConfig] = field(default_factory=dict)
    # Twin-graph relationships (design.md "Aggregation"), loaded from config
    # rather than inferred from event traffic, mirroring the real system's
    # Redis-cached twin graph.
    instance_interface_map: dict[str, str] = field(default_factory=dict)
    interface_parent_map: dict[str, str] = field(default_factory=dict)
    exec_extension_name: str = DEFAULT_EXEC_EXTENSION
    action_phase_extension_name: str = DEFAULT_ACTION_PHASE_EXTENSION
    action_id_extension_name: str = DEFAULT_ACTION_ID_EXTENSION
    histogram_buckets: tuple[float, ...] = DEFAULT_HISTOGRAM_BUCKETS
    # How long a cached DT->PT action request waits for its acknowledgement
    # before being dropped from the correlation cache (bounds its memory).
    # Defaults to window_seconds: an ack correlating to a request older than
    # the window could not contribute to a still-in-window observation.
    action_correlation_ttl_seconds: float | None = None
    # Upper bound on distinct twin instances tracked per interface. Series keys
    # come from event data on an unauthenticated sink and are retained for the
    # process's lifetime once created, so an unbounded instance identifier
    # (one per event, say) would grow both the window store and the Prometheus
    # registry without limit (ADR-0014). Set to 0 to disable the cap; the
    # default is generous next to the 1-5 neighbourhood scenarios in
    # docs/evaluation.md, where a few hundred instances is the realistic scale.
    max_instances_per_interface: int = 1000

    def __post_init__(self) -> None:
        if self.window_seconds <= 0:
            raise ConfigError("window_seconds must be > 0")
        if self.max_instances_per_interface < 0:
            raise ConfigError("max_instances_per_interface must be >= 0 (0 disables the cap)")
        if not (0 < self.listen_port <= 65535):
            raise ConfigError("listen_port must be in 1..65535")
        if len(self.histogram_buckets) == 0:
            raise ConfigError("histogram_buckets must not be empty")
        if self.action_correlation_ttl_seconds is not None and self.action_correlation_ttl_seconds <= 0:
            raise ConfigError("action_correlation_ttl_seconds must be > 0 when set")

        for name, iface in self.interfaces.items():
            if iface.name != name:
                raise ConfigError(
                    f"interfaces key {name!r} does not match TwinInterfaceConfig.name {iface.name!r}"
                )
            if not _bucket_contains(self.histogram_buckets, iface.desired_timeliness_td):
                raise ConfigError(
                    f"interface {name!r}: desired_timeliness_td={iface.desired_timeliness_td} is not one "
                    f"of the configured histogram_buckets {self.histogram_buckets}; ADR-0005 §3 needs an "
                    "exact bucket boundary at T_d, so add it explicitly rather than relying on an implicit "
                    "default"
                )
            if iface.enable_dt_to_pt and not _bucket_contains(self.histogram_buckets, iface.action_td):
                raise ConfigError(
                    f"interface {name!r}: action_desired_timeliness_td={iface.action_td} is not one of "
                    f"the configured histogram_buckets {self.histogram_buckets}"
                )

        for instance, interface in self.instance_interface_map.items():
            if interface not in self.interfaces:
                raise ConfigError(
                    f"instance_interface_map[{instance!r}] references unknown interface {interface!r}"
                )

    def action_ttl(self) -> float:
        return (
            self.action_correlation_ttl_seconds
            if self.action_correlation_ttl_seconds is not None
            else self.window_seconds
        )


def _seconds(value: Any) -> float:
    return parse_duration(value) if isinstance(value, str) else float(value)


_ENV_PREFIX = "KTWIN_ODTE_"


def _apply_env_overrides(payload: dict[str, Any]) -> dict[str, Any]:
    """Env-var overrides for container deployment (``KTWIN_ODTE_*``)."""
    payload = dict(payload)
    window = os.environ.get(f"{_ENV_PREFIX}WINDOW_SECONDS")
    if window is not None:
        payload["window_seconds"] = window
    host = os.environ.get(f"{_ENV_PREFIX}LISTEN_HOST")
    if host is not None:
        payload["listen_host"] = host
    port = os.environ.get(f"{_ENV_PREFIX}LISTEN_PORT")
    if port is not None:
        payload["listen_port"] = int(port)
    return payload


def load_from_json(source: str | Path | Mapping[str, Any]) -> CollectorConfig:
    """Load a :class:`CollectorConfig` from a JSON file path or a mapping.

    See the module docstring / README for the JSON schema. Example::

        {
          "window_seconds": "5m",
          "listen_port": 8080,
          "interfaces": {
            "airq": {"desired_timeliness_td": 0.2, "nominal_update_period": 10}
          },
          "instance_interface_map": {"airq-001": "airq"},
          "histogram_buckets": [0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0]
        }
    """
    if isinstance(source, Mapping):
        payload: dict[str, Any] = dict(source)
    else:
        payload = json.loads(Path(source).read_text(encoding="utf-8"))

    payload = _apply_env_overrides(payload)

    interfaces: dict[str, TwinInterfaceConfig] = {}
    for name, spec in payload.get("interfaces", {}).items():
        interfaces[name] = TwinInterfaceConfig(
            name=name,
            desired_timeliness_td=_seconds(spec["desired_timeliness_td"]),
            nominal_update_period=_seconds(spec["nominal_update_period"]),
            enable_dt_to_pt=bool(spec.get("enable_dt_to_pt", False)),
            action_desired_timeliness_td=(
                _seconds(spec["action_desired_timeliness_td"])
                if "action_desired_timeliness_td" in spec
                else None
            ),
            expected_actions_per_second=spec.get("expected_actions_per_second"),
            expected_heartbeats_per_second=spec.get("expected_heartbeats_per_second"),
        )

    buckets = tuple(sorted({float(b) for b in payload.get("histogram_buckets", DEFAULT_HISTOGRAM_BUCKETS)}))

    return CollectorConfig(
        window_seconds=_seconds(payload.get("window_seconds", DEFAULT_WINDOW_SECONDS)),
        listen_host=payload.get("listen_host", "0.0.0.0"),
        listen_port=int(payload.get("listen_port", 8080)),
        interfaces=interfaces,
        instance_interface_map=dict(payload.get("instance_interface_map", {})),
        interface_parent_map=dict(payload.get("interface_parent_map", {})),
        exec_extension_name=payload.get("exec_extension_name", DEFAULT_EXEC_EXTENSION),
        action_phase_extension_name=payload.get(
            "action_phase_extension_name", DEFAULT_ACTION_PHASE_EXTENSION
        ),
        action_id_extension_name=payload.get("action_id_extension_name", DEFAULT_ACTION_ID_EXTENSION),
        histogram_buckets=buckets,
        action_correlation_ttl_seconds=(
            _seconds(payload["action_correlation_ttl_seconds"])
            if "action_correlation_ttl_seconds" in payload
            else None
        ),
        max_instances_per_interface=int(payload.get("max_instances_per_interface", 1000)),
    )
