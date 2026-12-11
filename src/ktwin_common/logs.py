"""Structured JSON logging.

Every run of every component must be reconstructable from its logs when a
result looks odd, so records are JSON lines with a stable schema and any
``extra`` fields merged in. Level comes from ``KTWIN_LOG_LEVEL``.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from typing import Any

__all__ = ["JsonFormatter", "configure", "get_logger"]

_RESERVED = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)

_configured = False


class JsonFormatter(logging.Formatter):
    """Render a record as one JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
            + f".{int(record.msecs):03d}Z",
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key in _RESERVED or key.startswith("_"):
                continue
            try:
                json.dumps(value)
            except (TypeError, ValueError):
                value = repr(value)
            payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, separators=(",", ":"))


def configure(level: str | None = None, stream: Any = None) -> None:
    """Install the JSON formatter on the root logger (idempotent)."""
    global _configured
    resolved = (level or os.environ.get("KTWIN_LOG_LEVEL") or "INFO").upper()
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    if _configured:
        root.setLevel(resolved)
        return
    root.handlers = [handler]
    root.setLevel(resolved)
    _configured = True


def get_logger(name: str) -> logging.Logger:
    """Return a logger, configuring JSON output on first use."""
    if not _configured:
        configure()
    return logging.getLogger(name)
