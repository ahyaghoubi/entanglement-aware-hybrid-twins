"""A JSON/patch HTTP client with an injectable transport.

The EAC talks to three HTTP APIs — Prometheus, the RabbitMQ management API and
the Kubernetes API server — and its policy tests must run with no network. So
all I/O goes through a :class:`Transport`; :class:`UrllibTransport` is the real
one and :class:`FakeTransport` is the scripted one used in tests.
"""

from __future__ import annotations

import base64
import json
import ssl
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request as UrlRequest
from urllib.request import urlopen

from .logs import get_logger

__all__ = [
    "FakeTransport",
    "HttpClient",
    "HttpError",
    "Transport",
    "UrllibTransport",
]

_log = get_logger(__name__)


class HttpError(RuntimeError):
    """A non-2xx response or a transport failure."""

    def __init__(self, status: int, url: str, body: bytes = b"") -> None:
        super().__init__(f"HTTP {status} for {url}: {body[:200]!r}")
        self.status = status
        self.url = url
        self.body = body


class Transport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, dict[str, str], bytes]:
        ...


@dataclass
class UrllibTransport:
    """Real HTTP via ``urllib``. ``ca_file`` supports the in-cluster CA bundle."""

    ca_file: str | None = None
    insecure: bool = False

    def request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, dict[str, str], bytes]:
        request = UrlRequest(url, data=body, method=method.upper())
        for key, value in headers.items():
            request.add_header(key, value)
        context: ssl.SSLContext | None = None
        if url.startswith("https://"):
            if self.insecure:
                context = ssl._create_unverified_context()  # noqa: SLF001 - explicit opt-in
            elif self.ca_file:
                context = ssl.create_default_context(cafile=self.ca_file)
            else:
                context = ssl.create_default_context()
        try:
            with urlopen(request, timeout=timeout, context=context) as response:
                payload = response.read()
                return (
                    int(response.status),
                    {key.lower(): value for key, value in response.headers.items()},
                    payload,
                )
        except HTTPError as exc:  # 4xx/5xx still carry a body worth surfacing
            try:
                return int(exc.code), {k.lower(): v for k, v in (exc.headers or {}).items()}, exc.read()
            finally:
                exc.close()  # an HTTPError holds the response socket open until closed
        except URLError as exc:
            raise HttpError(0, url, str(exc).encode()) from exc


@dataclass
class FakeTransport:
    """Scripted transport for tests.

    ``routes`` maps a ``"METHOD /path-substring"`` key to either a
    ``(status, body)`` tuple, a JSON-serialisable object (implies 200) or a
    callable taking the request tuple and returning ``(status, headers, body)``.
    Every call is appended to :attr:`calls`, so tests can assert on what the
    controller *did*, not only on what it decided.
    """

    routes: dict[str, Any] = field(default_factory=dict)
    calls: list[tuple[str, str, bytes | None]] = field(default_factory=list)
    default: tuple[int, Any] | None = None

    def request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, dict[str, str], bytes]:
        self.calls.append((method.upper(), url, body))
        for key, value in self.routes.items():
            key_method, _, key_path = key.partition(" ")
            if key_method.upper() != method.upper():
                continue
            if key_path and key_path not in url:
                continue
            if callable(value):
                return value((method.upper(), url, dict(headers), body))
            if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], int):
                status, payload = value
            else:
                status, payload = 200, value
            return status, {"content-type": "application/json"}, _encode(payload)
        if self.default is not None:
            status, payload = self.default
            return status, {"content-type": "application/json"}, _encode(payload)
        return 404, {}, b"no fake route"

    def calls_for(self, method: str, path_fragment: str) -> list[tuple[str, str, bytes | None]]:
        return [
            call
            for call in self.calls
            if call[0] == method.upper() and path_fragment in call[1]
        ]


def _encode(payload: Any) -> bytes:
    if isinstance(payload, (bytes, bytearray)):
        return bytes(payload)
    if isinstance(payload, str):
        return payload.encode("utf-8")
    return json.dumps(payload).encode("utf-8")


@dataclass
class HttpClient:
    """Thin JSON client with one authentication scheme at a time.

    ``token`` is sent as a bearer token — that is what the Kubernetes API server
    expects for a service-account token. ``basic_auth`` is a
    ``(username, password)`` pair sent as HTTP Basic, which is what the
    **RabbitMQ management API** expects: it does not accept bearer tokens unless
    the broker has OAuth2 configured separately. Passing both is a configuration
    error and is rejected, so a deployment cannot quietly send the wrong one.

    Neither credential is ever placed in a URL or in an exception message
    (:class:`HttpError` carries status, URL and a truncated body only), so
    credentials do not leak into logs.
    """

    base_url: str
    token: str | None = None
    basic_auth: tuple[str, str] | None = None
    timeout: float = 5.0
    transport: Transport | None = None
    retries: int = 2
    backoff: float = 0.2
    sleep: Callable[[float], None] = time.sleep

    def __post_init__(self) -> None:
        self.base_url = self.base_url.rstrip("/")
        if self.token and self.basic_auth:
            raise ValueError(
                "pass either token (bearer) or basic_auth, not both — "
                "the Kubernetes API wants bearer, the RabbitMQ management API wants Basic"
            )
        if self.basic_auth is not None:
            if len(self.basic_auth) != 2 or not all(
                isinstance(part, str) for part in self.basic_auth
            ):
                raise ValueError("basic_auth must be a (username, password) pair of strings")
        if self.transport is None:
            self.transport = UrllibTransport()

    def _headers(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        elif self.basic_auth is not None:
            username, password = self.basic_auth
            encoded = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {encoded}"
        if extra:
            headers.update(extra)
        return headers

    def _url(self, path: str, params: Mapping[str, Any] | None = None) -> str:
        url = path if path.startswith("http") else f"{self.base_url}/{path.lstrip('/')}"
        if params:
            url = f"{url}?{urlencode({k: v for k, v in params.items() if v is not None})}"
        return url

    def _send(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        body: bytes | None = None,
        content_type: str | None = None,
    ) -> bytes:
        url = self._url(path, params)
        headers = self._headers({"Content-Type": content_type} if content_type else None)
        assert self.transport is not None
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                status, _resp_headers, payload = self.transport.request(
                    method, url, headers, body, self.timeout
                )
            except HttpError as exc:
                last = exc
                status, payload = exc.status, exc.body
            else:
                if 200 <= status < 300:
                    return payload
                last = HttpError(status, url, payload)
                if status < 500 and status != 429:
                    raise last
            if attempt < self.retries:
                delay = self.backoff * (2**attempt)
                _log.warning(
                    "retrying", extra={"url": url, "attempt": attempt + 1, "delay": delay}
                )
                self.sleep(delay)
        assert last is not None
        raise last

    def get_json(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        payload = self._send("GET", path, params=params)
        return json.loads(payload) if payload else None

    def post_json(self, path: str, obj: Any) -> Any:
        payload = self._send(
            "POST", path, body=_encode(obj), content_type="application/json"
        )
        return json.loads(payload) if payload else None

    def patch(self, path: str, body: Any, content_type: str) -> Any:
        """PATCH with an explicit content type (Kubernetes needs merge/strategic)."""
        payload = self._send("PATCH", path, body=_encode(body), content_type=content_type)
        return json.loads(payload) if payload else None

    def delete(self, path: str) -> None:
        self._send("DELETE", path)
