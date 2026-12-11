"""The ODTE Collector core and its HTTP routes.

The collector is a Knative Trigger sink: it receives CloudEvents (binary or
structured mode, per ``ktwin_common.cloudevents``) from the KTWIN event
stream and exports Prometheus metrics (ADR-0005; ``docs/design.md`` "The ODTE
metric, made concrete").

Event routing convention (platform-specific, not part of the published
metric) -- verified 03/09/2026 against the REAL dispatcher
(``ktwin-dispatchers``' ``cmd/mqtt-dispatcher/main.go``), not assumed: an
earlier version of this module expected an explicit ``subject`` attribute
and a ``twininterface`` CloudEvent extension, which the real dispatcher
never sets. What it actually constructs from an MQTT topic
``ktwin.real.<interface>.<instance>`` is ``type="ktwin.real.<interface>"``
and ``source="<instance>"`` -- no extension at all:
- A CloudEvent's ``source`` attribute is the twin instance id.
- A CloudEvent's ``type`` attribute is ``ktwin.real.<interface>`` (PT->DT)
  or ``ktwin.virtual.<interface>`` (DT->PT); the twin interface name is
  everything after that fixed prefix (:func:`interface_from_event_type`).
- A normal state-update event (no action-phase extension set) is a PT->DT
  observation (Eq. 2).
- DT->PT action correlation (Eq. 7), when an interface has
  ``enable_dt_to_pt=True``, uses two more CloudEvent extensions: one marking
  the event's phase (default name ``actionphase``, values ``requested`` /
  ``completed``) and one correlating a request with its acknowledgement
  (default name ``actionid``). A ``completed`` event's CloudEvent ``time`` is
  read as the PT's acknowledgement production time (t_PT_ack); the matching
  ``requested`` event's ``time`` is cached as t_DT_request.
- DT->PT availability (Eq. 10) is heartbeat-based and does not travel through
  CloudEvents: ``POST /heartbeat`` is a small dedicated endpoint.

Routes: ``POST /`` and ``POST /events`` (the CloudEvent sink, equivalent),
``GET /metrics`` (Prometheus), ``GET /healthz`` (added automatically by
``ktwin_common.httpsrv.serve``), ``GET /odte`` (JSON debug snapshot) and
``POST /heartbeat``. A malformed CloudEvent returns 400 and is counted
(``ktwin_collector_events_malformed_total``); it never crashes the sink.
Accepted events return 204 (Knative-friendly — no response body expected).
"""

from __future__ import annotations

import time
from typing import Any

from ktwin_common.cloudevents import CloudEvent, CloudEventError, from_http
from ktwin_common.httpsrv import (
    Request,
    Response,
    Route,
    Server,
    empty_response,
    json_response,
    serve,
    text_response,
)
from ktwin_common.logs import get_logger
from ktwin_common.promtext import Registry
from ktwin_common.timeutil import Clock, SystemClock, format_rfc3339, parse_rfc3339

from . import aggregate
from .config import CollectorConfig
from .metrics import Metrics
from .observation import compute_dt_to_pt_observation, compute_exec_seconds, compute_pt_to_dt_observation
from .windows import DT_TO_PT, PT_TO_DT, ODTEResult, SeriesKey, WindowStore

__all__ = [
    "Collector", "build_routes", "run", "COMPLETION_EVENT_TYPE_PREFIX", "REAL_EVENT_TYPE_PREFIX",
    "VIRTUAL_EVENT_TYPE_PREFIX", "interface_from_event_type",
]

# ktwin-dispatchers' cmd/mqtt-dispatcher/main.go::splitRoutingKeyInCloudEvents
# builds these two prefixes from an MQTT topic's first three
# dot-separated segments (`ktwin.real.<interface>` / `ktwin.virtual.<interface>`,
# from a `ktwin.real.<interface>.<instance>` topic) -- matches
# pkg/event/constants.go's EVENT_TYPE_REAL_GENERATED/EVENT_TYPE_VIRTUAL_GENERATED
# format strings, verified against both on 02-03/09/2026.
REAL_EVENT_TYPE_PREFIX = "ktwin.real."
VIRTUAL_EVENT_TYPE_PREFIX = "ktwin.virtual."
# Campaign 2 (ADR-0029): a twin announces each real event it has finished
# with `ktwin.completion.<interface>`, carrying `producedtime` and
# `completedtime` extensions, so the observation covers queueing, cold start
# and processing -- the path the platform controls -- instead of the raw
# event's delivery to this collector, which ran in parallel with the twin.
COMPLETION_EVENT_TYPE_PREFIX = "ktwin.completion."
PRODUCED_TIME_EXTENSION = "producedtime"
COMPLETED_TIME_EXTENSION = "completedtime"


def interface_from_event_type(event_type: str) -> str | None:
    """Strip the real/virtual/completion prefix from a CloudEvent ``type`` to
    get the twin interface name, or ``None`` if ``event_type`` matches none."""
    for prefix in (REAL_EVENT_TYPE_PREFIX, VIRTUAL_EVENT_TYPE_PREFIX, COMPLETION_EVENT_TYPE_PREFIX):
        if event_type.startswith(prefix):
            return event_type[len(prefix) :]
    return None

_log = get_logger(__name__)


class Collector:
    """The non-HTTP core: CloudEvent/heartbeat processing, gauges, snapshots."""

    def __init__(
        self,
        config: CollectorConfig,
        *,
        clock: Clock | None = None,
        registry: Registry | None = None,
    ) -> None:
        self.config = config
        self.clock = clock or SystemClock()
        self.registry = registry or Registry()
        self.metrics = Metrics(self.registry, config.histogram_buckets)
        self.store = WindowStore(config.window_seconds)
        # (interface, instance, action_id) -> (t_dt_request, cached_at_receipt_time)
        self._action_cache: dict[tuple[str, str, str], tuple[float, float]] = {}

    # -- CloudEvent sink --------------------------------------------------- #

    def process_cloudevent(self, event: CloudEvent, *, receipt_time: float) -> tuple[int, dict[str, Any] | None]:
        """Record one accepted CloudEvent. Returns ``(status, json_body_or_None)``."""
        started = time.perf_counter()
        self.metrics.events_received.inc()
        try:
            status, body = self._route_event(event, receipt_time)
        finally:
            elapsed = time.perf_counter() - started
            self.metrics.processing_seconds_total.inc(amount=elapsed)
            self.metrics.mark_event_processed()
        return status, body

    def _route_event(self, event: CloudEvent, receipt_time: float) -> tuple[int, dict[str, Any] | None]:
        if event.time is None:
            self.metrics.events_malformed.inc()
            return 400, {"error": "CloudEvent missing required 'time' attribute (ADR-0005 Eq. 2 t_i^PT)"}

        instance = event.source
        if not instance:
            self.metrics.events_malformed.inc()
            return 400, {"error": "CloudEvent missing required 'source' (used as twin_instance)"}

        interface = interface_from_event_type(event.type)
        if not interface:
            self.metrics.events_malformed.inc()
            return 400, {
                "error": f"CloudEvent type {event.type!r} does not start with "
                f"{REAL_EVENT_TYPE_PREFIX!r}, {VIRTUAL_EVENT_TYPE_PREFIX!r} or "
                f"{COMPLETION_EVENT_TYPE_PREFIX!r} (twin_interface)"
            }

        # Only configured interfaces are tracked. This is a correctness rule
        # first — without a configured T_d and expected update rate there is no
        # T and no R to compute (ADR-0005) — and a robustness rule second: the
        # sink is unauthenticated, and both the window store and the Prometheus
        # registry are keyed by these attacker-supplied strings, so accepting
        # arbitrary interface names would let a stream of events create
        # unbounded series that are never scraped and never released
        # (ADR-0014).
        if interface not in self.config.interfaces:
            self.metrics.events_unknown_interface.inc()
            _log.warning(
                "event for unconfigured interface rejected",
                extra={"twin_interface": interface},
            )
            return 400, {
                "error": f"interface {interface!r} is not configured on this collector",
                "configured": sorted(self.config.interfaces),
            }

        if not self.store.tracks_instance(interface, instance) and self._at_instance_cap(interface):
            self.metrics.events_instance_cap.inc()
            _log.warning(
                "instance cap reached; event rejected",
                extra={
                    "twin_interface": interface,
                    "twin_instance": instance,
                    "cap": self.config.max_instances_per_interface,
                },
            )
            return 429, {
                "error": f"interface {interface!r} already tracks its maximum of "
                f"{self.config.max_instances_per_interface} instances"
            }

        if event.type.startswith(COMPLETION_EVENT_TYPE_PREFIX):
            return self._process_completion(event, interface, instance, receipt_time)

        phase = (event.ext(self.config.action_phase_extension_name) or "").strip().lower()
        if phase == "requested":
            self._process_action_requested(event, interface, instance, receipt_time)
        elif phase == "completed":
            self._process_action_completed(event, interface, instance, receipt_time)
        else:
            self._process_state_update(event, interface, instance, receipt_time)
        return 204, None

    def _at_instance_cap(self, interface: str) -> bool:
        """True when this interface already tracks its maximum distinct instances."""
        cap = self.config.max_instances_per_interface
        if cap <= 0:  # 0 or negative disables the cap
            return False
        return self.store.instance_count(interface) >= cap

    def _process_state_update(self, event: CloudEvent, interface: str, instance: str, receipt_time: float) -> None:
        exec_seconds = compute_exec_seconds(event.ext_float(self.config.exec_extension_name))
        result = compute_pt_to_dt_observation(
            producer_time=event.time, receipt_time=receipt_time, exec_seconds=exec_seconds
        )
        key = SeriesKey(interface, instance, PT_TO_DT)
        self.store.record_observation(key, at=receipt_time, value=result.value)
        labels = self.metrics.labels(interface, instance, PT_TO_DT)
        self.metrics.observation_seconds.observe(result.value, labels)
        self.metrics.events_accepted.inc({"direction": PT_TO_DT})
        if result.negative:
            self.metrics.negative_observations.inc(labels)
            _log.warning(
                "negative pt_to_dt observation clamped to 0",
                extra={"twin_interface": interface, "twin_instance": instance, "raw_value": result.raw_value},
            )

    def _process_completion(
        self, event: CloudEvent, interface: str, instance: str, receipt_time: float
    ) -> tuple[int, dict[str, Any] | None]:
        """A twin's completion of one real event: o = completedtime - producedtime.

        Both instants come from the event itself, so neither this collector's
        receipt time nor the completion event's own delivery is inside the
        observation. ``execmillis`` is already part of the span and is NOT
        added again (the raw-event path adds it because there it is not).
        A completion without both times is malformed and counted as such:
        guessing either from the receipt time would put the delivery this
        design exists to exclude straight back in.
        """
        try:
            produced = parse_rfc3339(event.ext(PRODUCED_TIME_EXTENSION) or "")
            completed = parse_rfc3339(event.ext(COMPLETED_TIME_EXTENSION) or "")
        except ValueError:
            self.metrics.events_malformed.inc()
            return 400, {
                "error": f"completion event needs RFC 3339 {PRODUCED_TIME_EXTENSION!r} and "
                f"{COMPLETED_TIME_EXTENSION!r} extensions"
            }
        result = compute_pt_to_dt_observation(producer_time=produced, receipt_time=completed)
        key = SeriesKey(interface, instance, PT_TO_DT)
        self.store.record_observation(key, at=receipt_time, value=result.value)
        labels = self.metrics.labels(interface, instance, PT_TO_DT)
        self.metrics.observation_seconds.observe(result.value, labels)
        self.metrics.events_accepted.inc({"direction": PT_TO_DT})
        if result.negative:
            self.metrics.negative_observations.inc(labels)
            _log.warning(
                "negative completion observation clamped to 0",
                extra={"twin_interface": interface, "twin_instance": instance, "raw_value": result.raw_value},
            )
        return 204, None

    def _process_action_requested(
        self, event: CloudEvent, interface: str, instance: str, receipt_time: float
    ) -> None:
        iface_cfg = self.config.interfaces.get(interface)
        if iface_cfg is None or not iface_cfg.enable_dt_to_pt:
            return
        self.store.record_action_requested(interface, instance, at=receipt_time)
        action_id = event.ext(self.config.action_id_extension_name)
        if action_id:
            self._action_cache[(interface, instance, action_id)] = (event.time, receipt_time)
        self._prune_action_cache(receipt_time)

    def _process_action_completed(
        self, event: CloudEvent, interface: str, instance: str, receipt_time: float
    ) -> None:
        iface_cfg = self.config.interfaces.get(interface)
        if iface_cfg is None or not iface_cfg.enable_dt_to_pt:
            return
        self.store.record_action_completed(interface, instance, at=receipt_time)

        action_id = event.ext(self.config.action_id_extension_name)
        cached = self._action_cache.pop((interface, instance, action_id), None) if action_id else None
        if cached is None:
            _log.debug(
                "action ack with no matching cached request; T not updated for this ack",
                extra={"twin_interface": interface, "twin_instance": instance, "action_id": action_id},
            )
            return
        t_dt_request, _cached_at = cached

        exec_seconds = compute_exec_seconds(event.ext_float(self.config.exec_extension_name))
        ack_ptdt = compute_pt_to_dt_observation(
            producer_time=event.time, receipt_time=receipt_time, exec_seconds=exec_seconds
        )
        result = compute_dt_to_pt_observation(
            dt_request_time=t_dt_request, pt_ack_time=event.time, pt_to_dt_observation=ack_ptdt.value
        )
        key = SeriesKey(interface, instance, DT_TO_PT)
        self.store.record_observation(key, at=receipt_time, value=result.value)
        labels = self.metrics.labels(interface, instance, DT_TO_PT)
        self.metrics.observation_seconds.observe(result.value, labels)
        self.metrics.events_accepted.inc({"direction": DT_TO_PT})
        if result.negative:
            self.metrics.negative_observations.inc(labels)
            _log.warning(
                "negative dt_to_pt observation clamped to 0",
                extra={"twin_interface": interface, "twin_instance": instance, "raw_value": result.raw_value},
            )

    def _prune_action_cache(self, now: float) -> None:
        ttl = self.config.action_ttl()
        cutoff = now - ttl
        expired = [key for key, (_req_time, cached_at) in self._action_cache.items() if cached_at < cutoff]
        for key in expired:
            del self._action_cache[key]

    # -- Heartbeats (DT->PT Eq. 10) ---------------------------------------- #

    def process_heartbeat(self, interface: str, instance: str, *, receipt_time: float) -> tuple[int, dict[str, Any] | None]:
        iface_cfg = self.config.interfaces.get(interface)
        if iface_cfg is None or not iface_cfg.enable_dt_to_pt:
            return 400, {"error": f"DT->PT is not enabled for interface {interface!r}"}
        self.store.record_heartbeat(interface, instance, at=receipt_time)
        return 204, None

    # -- Gauges / snapshot --------------------------------------------------- #

    def recompute_gauges(self, now: float) -> None:
        """Prune, then set (or clear) every T/R/A/ODTE gauge from the current window."""
        self.store.prune_all(now)
        self._prune_action_cache(now)

        for interface, iface_cfg in self.config.interfaces.items():
            for instance in self.store.known_pt_to_dt_instances(interface):
                result = self.store.odte_pt_to_dt(
                    interface, instance, iface_cfg.desired_timeliness_td, iface_cfg.expected_update_rate_hz
                )
                self._set_gauges(interface, instance, PT_TO_DT, result)
            if iface_cfg.enable_dt_to_pt:
                for instance in self.store.known_dt_to_pt_instances(interface):
                    result = self.store.odte_dt_to_pt(
                        interface, instance, iface_cfg.action_td, iface_cfg.expected_heartbeats_per_second
                    )
                    self._set_gauges(interface, instance, DT_TO_PT, result)

    def _set_gauges(self, interface: str, instance: str, direction: str, result: ODTEResult) -> None:
        labels = self.metrics.labels(interface, instance, direction)
        self.metrics.set_or_clear(self.metrics.timeliness, result.timeliness, labels)
        self.metrics.set_or_clear(self.metrics.reliability, result.reliability, labels)
        self.metrics.set_or_clear(self.metrics.availability, result.availability, labels)
        self.metrics.set_or_clear(self.metrics.odte, result.odte, labels)

    def render_metrics(self) -> str:
        self.recompute_gauges(self.clock.now())
        return self.metrics.render_for_scrape()

    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        """A JSON debug snapshot. ``pt_to_dt``/``dt_to_pt`` are always separate keys
        at every level (instance/interface/system) — ADR-0005 Eq. (12) forbids a
        single combined ODTE across directions, so this API never produces one.
        """
        now = self.clock.now() if now is None else now
        self.store.prune_all(now)
        self._prune_action_cache(now)

        pairs: set[tuple[str, str]] = set()
        for interface, iface_cfg in self.config.interfaces.items():
            pairs.update((interface, instance) for instance in self.store.known_pt_to_dt_instances(interface))
            if iface_cfg.enable_dt_to_pt:
                pairs.update((interface, instance) for instance in self.store.known_dt_to_pt_instances(interface))
        for instance, interface in self.config.instance_interface_map.items():
            if interface in self.config.interfaces:
                pairs.add((interface, instance))

        instances_payload: dict[str, Any] = {}
        per_interface: dict[str, dict[str, list[ODTEResult]]] = {}
        for interface, instance in sorted(pairs):
            iface_cfg = self.config.interfaces[interface]
            pt_result = self.store.odte_pt_to_dt(
                interface, instance, iface_cfg.desired_timeliness_td, iface_cfg.expected_update_rate_hz
            )
            dt_result: ODTEResult | None = None
            if iface_cfg.enable_dt_to_pt:
                dt_result = self.store.odte_dt_to_pt(
                    interface, instance, iface_cfg.action_td, iface_cfg.expected_heartbeats_per_second
                )
            instances_payload[instance] = {
                "twin_interface": interface,
                "pt_to_dt": _result_to_dict(pt_result),
                "dt_to_pt": _result_to_dict(dt_result) if dt_result is not None else _empty_result_dict(),
            }
            bucket = per_interface.setdefault(interface, {"pt_to_dt": [], "dt_to_pt": []})
            bucket["pt_to_dt"].append(pt_result)
            if dt_result is not None:
                bucket["dt_to_pt"].append(dt_result)

        interfaces_payload = {
            interface: {
                "pt_to_dt": _aggregate_to_dict(by_direction["pt_to_dt"]),
                "dt_to_pt": _aggregate_to_dict(by_direction["dt_to_pt"]),
            }
            for interface, by_direction in per_interface.items()
        }

        systems_grouping = aggregate.group_interfaces_by_system(
            self.config.interface_parent_map, sorted(per_interface)
        )
        systems_payload: dict[str, Any] = {}
        for system, interfaces in systems_grouping.items():
            pt_results = [r for i in interfaces for r in per_interface.get(i, {}).get("pt_to_dt", [])]
            dt_results = [r for i in interfaces for r in per_interface.get(i, {}).get("dt_to_pt", [])]
            systems_payload[system] = {
                "pt_to_dt": _aggregate_to_dict(pt_results),
                "dt_to_pt": _aggregate_to_dict(dt_results),
            }

        return {
            "generated_at": format_rfc3339(now),
            "window_seconds": self.config.window_seconds,
            "instances": instances_payload,
            "interfaces": interfaces_payload,
            "systems": systems_payload,
        }


def _result_to_dict(result: ODTEResult) -> dict[str, Any]:
    return {
        "timeliness": result.timeliness,
        "reliability": result.reliability,
        "availability": result.availability,
        "odte": result.odte,
        "observation_count": result.observation_count,
    }


def _empty_result_dict() -> dict[str, Any]:
    return {"timeliness": None, "reliability": None, "availability": None, "odte": None, "observation_count": 0}


def _aggregate_to_dict(results: list[ODTEResult]) -> dict[str, Any]:
    def agg(attr: str) -> dict[str, Any]:
        values = [getattr(r, attr) for r in results]
        result = aggregate.aggregate_values(values)
        return {"mean": result.mean, "min": result.minimum, "n": result.n}

    return {
        "timeliness": agg("timeliness"),
        "reliability": agg("reliability"),
        "availability": agg("availability"),
        "odte": agg("odte"),
        "instance_count": len(results),
    }


# -- HTTP routing ----------------------------------------------------------- #


def _handle_event(collector: Collector, request: Request) -> Response:
    receipt_time = collector.clock.now()
    try:
        event = from_http(request.headers, request.body)
    except CloudEventError as exc:
        collector.metrics.events_received.inc()
        collector.metrics.events_malformed.inc()
        _log.warning("malformed cloudevent rejected", extra={"error": str(exc)})
        return json_response({"error": str(exc)}, 400)

    status, body = collector.process_cloudevent(event, receipt_time=receipt_time)
    if status == 204:
        return empty_response(204)
    return json_response(body, status)


def _handle_metrics(collector: Collector, _request: Request) -> Response:
    text = collector.render_metrics()
    return text_response(text, 200, collector.metrics.content_type)


def _handle_snapshot(collector: Collector, _request: Request) -> Response:
    return json_response(collector.snapshot())


def _handle_heartbeat(collector: Collector, request: Request) -> Response:
    try:
        payload = request.json() or {}
    except ValueError:
        return json_response({"error": "invalid JSON body"}, 400)
    if not isinstance(payload, dict):
        return json_response({"error": "heartbeat body must be a JSON object"}, 400)

    interface = payload.get("twin_interface")
    instance = payload.get("twin_instance")
    if not interface or not instance:
        return json_response({"error": "twin_interface and twin_instance are required"}, 400)

    status, body = collector.process_heartbeat(interface, instance, receipt_time=collector.clock.now())
    if status == 204:
        return empty_response(204)
    return json_response(body, status)


def build_routes(collector: Collector) -> list[Route]:
    """The collector's routes (see module docstring)."""
    return [
        Route("POST", "/", lambda req: _handle_event(collector, req)),
        Route("POST", "/events", lambda req: _handle_event(collector, req)),
        Route("GET", "/metrics", lambda req: _handle_metrics(collector, req)),
        Route("GET", "/odte", lambda req: _handle_snapshot(collector, req)),
        Route("POST", "/heartbeat", lambda req: _handle_heartbeat(collector, req)),
    ]


def run(config: CollectorConfig) -> Server:
    """Build and start (but not block on) a collector server for ``config``."""
    collector = Collector(config, clock=SystemClock())
    server = serve(build_routes(collector), host=config.listen_host, port=config.listen_port)
    return server.start()
