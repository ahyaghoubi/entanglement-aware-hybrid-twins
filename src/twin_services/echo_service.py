"""A minimal Twin Service: receives a state-update CloudEvent, performs a
configurable amount of simulated work, updates its in-memory twin state, and
emits a response CloudEvent carrying the **``execmillis`` extension** -- the
measured time it took to change state -- so the ODTE Collector can populate
``t_exec`` in ADR-0005 Eq. (2) (``o = t_DT - t_PT + t_exec``).

Simulated work is **busy**, not ``time.sleep``: a sleeping thread does not
consume CPU, which would make the CPU-seconds-per-event sustainability
comparison (docs/evaluation.md H5: "CPU-seconds per processed event... is
the primary" metric) meaningless. A real Twin Service does *something* with
the CPU (validation, unit conversion, a control computation); ``--work-ms``
approximates that by busy-spinning for approximately that many milliseconds,
polling the clock rather than counting fixed iterations so the measured
wall time tracks ``--work-ms`` regardless of host CPU speed.

Routes: ``POST /events`` (the CloudEvent sink), ``GET /state`` (debug
snapshot of in-memory twin state), ``GET /healthz`` (added automatically by
``ktwin_common.httpsrv.serve``), ``GET /metrics`` (Prometheus). A malformed
CloudEvent returns 400 and is counted (``echo_events_malformed_total``); the
service never crashes on one bad event.

If ``--sink-url`` is configured, the response CloudEvent is POSTed there in
**binary** content mode (``ce-*`` headers) and the HTTP response to the
inbound request is empty (204). Otherwise the response CloudEvent is
returned directly in the HTTP response body in **structured** content mode
(``application/cloudevents+json``) -- so both CloudEvents HTTP binding modes
are exercised by this one service, on the outbound side, depending on
configuration (the inbound side already accepts both, via
``ktwin_common.cloudevents.from_http``).

The incoming event's twin instance is its ``source`` attribute and its twin
interface is the ``ktwin.real.``/``ktwin.virtual.`` prefix stripped from
``type`` -- the real KTWIN dispatcher's own addressing convention (see
``odte_collector.server``'s module docstring), not a ``subject`` attribute
or ``twininterface`` extension. The response event reuses ``source`` for
that same instance and reports ``ktwin.virtual.<interface>`` as its own
``type``, since it is the DT, not the PT, producing it.
"""

from __future__ import annotations

import argparse
import sys
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Sequence

from ktwin_common.cloudevents import CloudEvent, CloudEventError, from_http, to_http
from ktwin_common.httpclient import HttpError, Transport, UrllibTransport
from ktwin_common.httpsrv import (
    Request,
    Response,
    Route,
    Server,
    empty_response,
    json_response,
    metrics_route,
    serve,
)
from ktwin_common.logs import configure, get_logger
from ktwin_common.promtext import Registry
from ktwin_common.timeutil import Clock, SystemClock

__all__ = ["EchoService", "EchoServiceConfig", "build_routes", "main"]

# Mirrors odte_collector.server's REAL_EVENT_TYPE_PREFIX/VIRTUAL_EVENT_TYPE_PREFIX
# (kept local rather than imported: every top-level src/ package depends only
# on ktwin_common, never on a sibling service package -- see src/DESIGN.md).
_REAL_EVENT_TYPE_PREFIX = "ktwin.real."
_VIRTUAL_EVENT_TYPE_PREFIX = "ktwin.virtual."


def _interface_from_event_type(event_type: str) -> str | None:
    for prefix in (_REAL_EVENT_TYPE_PREFIX, _VIRTUAL_EVENT_TYPE_PREFIX):
        if event_type.startswith(prefix):
            return event_type[len(prefix) :]
    return None


_log = get_logger(__name__)


def _simulate_work(work_ms: float) -> None:
    """Busy-spin for approximately ``work_ms`` milliseconds (see module
    docstring for why busy, not sleeping)."""
    if work_ms <= 0.0:
        return
    deadline = time.perf_counter() + work_ms / 1000.0
    accumulator = 0
    while time.perf_counter() < deadline:
        accumulator = (accumulator + 1) % 1_000_003  # trivial arithmetic keeps the core busy


@dataclass
class EchoServiceConfig:
    work_ms: float = 0.0
    sink_url: str | None = None
    sink_timeout: float = 5.0
    listen_host: str = "0.0.0.0"
    listen_port: int = 8090

    def __post_init__(self) -> None:
        if self.work_ms < 0.0:
            raise ValueError("work_ms must be >= 0")
        if self.sink_timeout <= 0.0:
            raise ValueError("sink_timeout must be > 0")


class EchoService:
    """The non-HTTP core: state, work simulation, metrics, forwarding."""

    def __init__(
        self,
        config: EchoServiceConfig,
        *,
        clock: Clock | None = None,
        transport: Transport | None = None,
        registry: Registry | None = None,
    ) -> None:
        self.config = config
        self.clock = clock or SystemClock()
        self._transport = transport or UrllibTransport()
        self._state: dict[str, dict[str, Any]] = {}
        self.registry = registry or Registry()

        self.events_received = self.registry.counter("echo_events_received_total", "state-update CloudEvents received")
        self.events_malformed = self.registry.counter(
            "echo_events_malformed_total", "malformed CloudEvents rejected (400)"
        )
        self.events_forwarded = self.registry.counter(
            "echo_events_forwarded_total", "response events POSTed to the downstream sink"
        )
        self.forward_errors = self.registry.counter("echo_forward_errors_total", "downstream sink POST failures")
        self.exec_seconds = self.registry.histogram(
            "echo_exec_seconds",
            "measured time to change twin state (t_exec, ADR-0005 Eq. 2)",
            buckets=(0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1.0, 2.0),
        )

    @property
    def state(self) -> dict[str, dict[str, Any]]:
        return self._state

    def handle_event(self, event: CloudEvent) -> CloudEvent:
        """Process one state-update CloudEvent; returns the response CloudEvent."""
        self.events_received.inc()
        instance = event.source or "unknown"
        interface = _interface_from_event_type(event.type) or "unknown"

        started = time.perf_counter()
        _simulate_work(self.config.work_ms)
        self._state[instance] = dict(event.data_dict())
        elapsed_ms = max((time.perf_counter() - started) * 1000.0, 1e-6)
        self.exec_seconds.observe(elapsed_ms / 1000.0)

        return CloudEvent(
            id=str(uuid.uuid4()),
            source=instance,
            type=f"{_VIRTUAL_EVENT_TYPE_PREFIX}{interface}",
            time=self.clock.now(),
            data={"twin_instance": instance, "state": self._state[instance]},
            extensions={"execmillis": f"{elapsed_ms:.3f}"},
        )

    def forward(self, event: CloudEvent) -> bool:
        """POST ``event`` (binary content mode) to the configured downstream
        sink. Returns whether it was accepted; never raises."""
        if not self.config.sink_url:
            return False
        headers, body = to_http(event, structured=False)
        try:
            status, _headers, _body = self._transport.request(
                "POST", self.config.sink_url, headers, body, self.config.sink_timeout
            )
        except HttpError as exc:
            self.forward_errors.inc()
            _log.warning("downstream sink POST failed", extra={"sink_url": self.config.sink_url, "error": str(exc)})
            return False
        if not 200 <= status < 300:
            self.forward_errors.inc()
            _log.warning(
                "downstream sink rejected event", extra={"sink_url": self.config.sink_url, "status": status}
            )
            return False
        self.events_forwarded.inc()
        return True


def _handle_state_update(service: EchoService, request: Request) -> Response:
    try:
        event = from_http(request.headers, request.body)
    except CloudEventError as exc:
        service.events_malformed.inc()
        _log.warning("malformed cloudevent rejected", extra={"error": str(exc)})
        return json_response({"error": str(exc)}, 400)

    response_event = service.handle_event(event)

    if service.forward(response_event):
        return empty_response(204)

    headers, body = to_http(response_event, structured=True)
    headers.pop("Content-Length", None)
    return Response(200, headers, body)


def _handle_state_snapshot(service: EchoService, _request: Request) -> Response:
    return json_response(service.state)


def build_routes(service: EchoService) -> list[Route]:
    """The echo service's routes (see the module docstring)."""
    return [
        Route("POST", "/events", lambda req: _handle_state_update(service, req)),
        Route("GET", "/state", lambda req: _handle_state_snapshot(service, req)),
        metrics_route(lambda: service.registry.render(), Registry.CONTENT_TYPE),
    ]


def run(config: EchoServiceConfig) -> Server:
    """Build and start (but not block on) an echo service server for ``config``."""
    service = EchoService(config, clock=SystemClock())
    server = serve(build_routes(service), host=config.listen_host, port=config.listen_port)
    return server.start()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m twin_services.echo_service",
        description="Sample echo Twin Service: simulated work + execmillis (docs/design.md; ADR-0005 t_exec).",
    )
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument(
        "--work-ms", type=float, default=0.0, help="simulated busy-CPU work per state change, in milliseconds"
    )
    parser.add_argument(
        "--sink-url",
        default=None,
        help="downstream URL to POST the response CloudEvent to; omit to return it in the HTTP response instead",
    )
    args = parser.parse_args(argv)

    configure()
    config = EchoServiceConfig(
        work_ms=args.work_ms, sink_url=args.sink_url, listen_host=args.host, listen_port=args.port
    )
    service = EchoService(config, clock=SystemClock())
    server = serve(build_routes(service), host=config.listen_host, port=config.listen_port)
    _log.info("echo twin service starting", extra={"host": config.listen_host, "port": config.listen_port, "work_ms": args.work_ms})
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
