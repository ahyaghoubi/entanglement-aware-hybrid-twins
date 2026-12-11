"""CloudEvents 1.0 HTTP binding (binary and structured content modes).

KTWIN routes twin state updates as CloudEvents through the Knative Broker, so
every component that touches the event stream — the ODTE Collector, sample twin
services — speaks this binding. Only the subset the thesis needs is
implemented, and it is implemented against the specification text rather than a
third-party SDK so the artefact stays dependency-free.

Reference: CloudEvents v1.0.2 HTTP Protocol Binding, sections 3.1 (binary) and
3.2 (structured).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Mapping

from .timeutil import format_rfc3339, parse_rfc3339

__all__ = ["CloudEvent", "CloudEventError", "from_http", "to_http"]

_STRUCTURED_CONTENT_TYPE = "application/cloudevents+json"

# Attributes that are *not* extensions when seen as ce-* headers.
_CORE_ATTRIBUTES = frozenset(
    {
        "specversion",
        "id",
        "source",
        "type",
        "subject",
        "time",
        "datacontenttype",
        "dataschema",
    }
)


class CloudEventError(ValueError):
    """Raised when a payload is not a well-formed CloudEvent."""


@dataclass
class CloudEvent:
    """A CloudEvent, with extension attributes preserved verbatim.

    ``time`` is epoch seconds (UTC) or ``None`` when the producer omitted it.
    For ODTE purposes ``time`` is the instant the physical twin produced the
    update (ADR-0005, Eq. 2's ``t_i^{PT}``); the receipt instant is recorded by
    the consumer, never by the producer.
    """

    id: str
    source: str
    type: str
    specversion: str = "1.0"
    subject: str | None = None
    time: float | None = None
    datacontenttype: str | None = None
    dataschema: str | None = None
    data: Any = None
    extensions: dict[str, str] = field(default_factory=dict)

    def ext(self, name: str, default: str | None = None) -> str | None:
        """Return an extension attribute (CloudEvents names are lower-case)."""
        return self.extensions.get(name.lower(), default)

    def ext_float(self, name: str, default: float | None = None) -> float | None:
        """Return an extension attribute parsed as a float, or ``default``."""
        raw = self.ext(name)
        if raw is None or raw == "":
            return default
        try:
            return float(raw)
        except (TypeError, ValueError):
            return default

    def data_dict(self) -> dict[str, Any]:
        """Return ``data`` as a mapping, or an empty mapping."""
        if isinstance(self.data, dict):
            return self.data
        return {}


def _decode_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {str(key).lower(): value for key, value in headers.items()}


def _event_from_mapping(payload: Mapping[str, Any]) -> CloudEvent:
    missing = [key for key in ("id", "source", "type") if not payload.get(key)]
    if missing:
        raise CloudEventError(f"CloudEvent missing required attributes: {missing}")

    event_time: float | None = None
    raw_time = payload.get("time")
    if raw_time not in (None, ""):
        try:
            event_time = parse_rfc3339(str(raw_time))
        except ValueError as exc:
            raise CloudEventError(f"invalid CloudEvent time: {raw_time!r}") from exc

    data: Any = payload.get("data")
    if data is None and "data_base64" in payload:
        # Binary payloads are irrelevant to ODTE accounting; keep them opaque.
        data = payload.get("data_base64")

    extensions = {
        key.lower(): str(value)
        for key, value in payload.items()
        if key.lower() not in _CORE_ATTRIBUTES and key not in ("data", "data_base64")
    }

    return CloudEvent(
        id=str(payload["id"]),
        source=str(payload["source"]),
        type=str(payload["type"]),
        specversion=str(payload.get("specversion", "1.0")),
        subject=(str(payload["subject"]) if payload.get("subject") else None),
        time=event_time,
        datacontenttype=(
            str(payload["datacontenttype"]) if payload.get("datacontenttype") else None
        ),
        dataschema=(str(payload["dataschema"]) if payload.get("dataschema") else None),
        data=data,
        extensions=extensions,
    )


def from_http(headers: Mapping[str, str], body: bytes | None) -> CloudEvent:
    """Decode a CloudEvent from HTTP headers and body.

    Structured mode (``Content-Type: application/cloudevents+json``) and binary
    mode (``ce-*`` headers) are both accepted, as Knative may deliver either.
    """
    lowered = _decode_headers(headers)
    content_type = lowered.get("content-type", "")

    if content_type.split(";")[0].strip() == _STRUCTURED_CONTENT_TYPE:
        if not body:
            raise CloudEventError("structured-mode CloudEvent with empty body")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CloudEventError(f"structured-mode body is not JSON: {exc}") from exc
        if not isinstance(payload, Mapping):
            raise CloudEventError("structured-mode body is not a JSON object")
        return _event_from_mapping(payload)

    attributes: dict[str, Any] = {}
    for key, value in lowered.items():
        if key.startswith("ce-"):
            attributes[key[3:]] = value
    if not attributes:
        raise CloudEventError("no ce-* headers and no structured content type")

    data: Any = None
    if body:
        if content_type.split(";")[0].strip() == "application/json":
            try:
                data = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise CloudEventError(f"binary-mode body is not JSON: {exc}") from exc
        else:
            data = body
    attributes["data"] = data
    if content_type:
        attributes.setdefault("datacontenttype", content_type)
    return _event_from_mapping(attributes)


def to_http(event: CloudEvent, *, structured: bool = False) -> tuple[dict[str, str], bytes]:
    """Encode a CloudEvent for HTTP delivery. Returns ``(headers, body)``."""
    if structured:
        payload: dict[str, Any] = {
            "specversion": event.specversion,
            "id": event.id,
            "source": event.source,
            "type": event.type,
        }
        if event.subject:
            payload["subject"] = event.subject
        if event.time is not None:
            payload["time"] = format_rfc3339(event.time)
        if event.datacontenttype:
            payload["datacontenttype"] = event.datacontenttype
        if event.dataschema:
            payload["dataschema"] = event.dataschema
        if event.data is not None:
            payload["data"] = event.data
        payload.update(event.extensions)
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        return {"Content-Type": _STRUCTURED_CONTENT_TYPE, "Content-Length": str(len(body))}, body

    headers = {
        "ce-specversion": event.specversion,
        "ce-id": event.id,
        "ce-source": event.source,
        "ce-type": event.type,
    }
    if event.subject:
        headers["ce-subject"] = event.subject
    if event.time is not None:
        headers["ce-time"] = format_rfc3339(event.time)
    if event.dataschema:
        headers["ce-dataschema"] = event.dataschema
    for key, value in event.extensions.items():
        headers[f"ce-{key}"] = str(value)

    if event.data is None:
        body = b""
    elif isinstance(event.data, (bytes, bytearray)):
        body = bytes(event.data)
        headers["Content-Type"] = event.datacontenttype or "application/octet-stream"
    else:
        body = json.dumps(event.data, separators=(",", ":")).encode("utf-8")
        headers["Content-Type"] = event.datacontenttype or "application/json"
    headers["Content-Length"] = str(len(body))
    return headers, body
