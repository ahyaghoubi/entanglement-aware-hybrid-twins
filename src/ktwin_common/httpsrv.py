"""A small routed HTTP server built on ``http.server``.

Used by the ODTE Collector (a Knative Trigger sink), the forecaster's
KEDA ``metrics-api`` endpoint and the sample twin services. Threaded, with an
ephemeral-port mode so tests can bind port 0 and talk to a real socket.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import parse_qs, urlsplit

from .logs import get_logger

__all__ = [
    "Request",
    "Response",
    "Route",
    "Server",
    "empty_response",
    "json_response",
    "serve",
    "text_response",
]

_log = get_logger(__name__)


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, list[str]] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""

    def query_one(self, name: str, default: str | None = None) -> str | None:
        values = self.query.get(name)
        return values[0] if values else default

    def json(self) -> Any:
        if not self.body:
            return None
        return json.loads(self.body.decode("utf-8"))


@dataclass
class Response:
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""


def json_response(payload: Any, status: int = 200) -> Response:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return Response(status, {"Content-Type": "application/json"}, body)


def text_response(text: str, status: int = 200, content_type: str = "text/plain; charset=utf-8") -> Response:
    return Response(status, {"Content-Type": content_type}, text.encode("utf-8"))


def empty_response(status: int = 204) -> Response:
    return Response(status, {}, b"")


Handler = Callable[[Request], Response]


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    handler: Handler


class Server:
    """A running HTTP server. Use as a context manager in tests."""

    def __init__(self, routes: Sequence[Route], host: str = "0.0.0.0", port: int = 8080) -> None:
        self._table: dict[tuple[str, str], Handler] = {
            (route.method.upper(), route.path): route.handler for route in routes
        }
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "ktwin-thesis/0.1"

            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: N802
                _log.debug("http", extra={"peer": self.address_string(), "msg": fmt % args})

            def _dispatch(self, method: str) -> None:
                parts = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                request = Request(
                    method=method,
                    path=parts.path,
                    query=parse_qs(parts.query),
                    headers={key.lower(): value for key, value in self.headers.items()},
                    body=body,
                )
                handler = outer._table.get((method, parts.path))
                if handler is None:
                    response = text_response("not found\n", 404)
                else:
                    try:
                        response = handler(request)
                    except Exception as exc:  # noqa: BLE001 - a sink must not die on one event
                        _log.error("handler failed", extra={"path": parts.path, "error": repr(exc)})
                        response = text_response("internal error\n", 500)
                self.send_response(response.status)
                for key, value in response.headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(response.body)))
                self.end_headers()
                if response.body:
                    self.wfile.write(response.body)

            def do_GET(self) -> None:  # noqa: N802
                self._dispatch("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._dispatch("POST")

            def do_PUT(self) -> None:  # noqa: N802
                self._dispatch("PUT")

        self._httpd = ThreadingHTTPServer((host, port), _Handler)
        # Handler threads are daemons so a stuck connection can never block
        # process exit, but `block_on_close` is left on so `server_close()`
        # joins them and their connection sockets are closed deterministically.
        # Without it, keep-alive sockets are closed later by the garbage
        # collector, which surfaces as a ResourceWarning attributed to whatever
        # unrelated test happens to be running at collection time.
        self._httpd.daemon_threads = True
        self._httpd.block_on_close = True
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    def start(self) -> Server:
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        _log.info("listening", extra={"port": self.port})
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        if self._thread is not None:
            self._thread.join(timeout=5)
        # After the accept loop has stopped: joins handler threads (see
        # block_on_close above) and closes the listening socket.
        self._httpd.server_close()

    def serve_forever(self) -> None:
        _log.info("listening", extra={"port": self.port})
        try:
            self._httpd.serve_forever()
        except KeyboardInterrupt:  # pragma: no cover - operator interrupt
            pass
        finally:
            self._httpd.server_close()

    def __enter__(self) -> Server:
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.stop()


def serve(
    routes: Sequence[Route],
    host: str = "0.0.0.0",
    port: int = 8080,
    *,
    healthz: bool = True,
) -> Server:
    """Build a :class:`Server`, adding ``/healthz`` unless disabled."""
    table = list(routes)
    if healthz and not any(route.path == "/healthz" for route in table):
        table.append(Route("GET", "/healthz", lambda _req: text_response("ok\n")))
    return Server(table, host, port)


def metrics_route(render: Callable[[], str], content_type: str, path: str = "/metrics") -> Route:
    """A ``/metrics`` route for a :class:`~ktwin_common.promtext.Registry`."""

    def handler(_request: Request) -> Response:
        return Response(200, {"Content-Type": content_type}, render().encode("utf-8"))

    return Route("GET", path, handler)


def headers_of(mapping: Mapping[str, str]) -> dict[str, str]:
    """Lower-case a header mapping (helper for tests)."""
    return {key.lower(): value for key, value in mapping.items()}
