"""Shared, dependency-free helpers for the thesis platform components.

Everything in this package is standard-library only, on purpose: the thesis
artefacts must run on a bare Python 3.10+ interpreter on the evaluation
machine without a package index, and every component must be unit-testable
without a Kubernetes cluster.

Modules
-------
timeutil    RFC3339 / duration parsing, injectable clocks
cloudevents CloudEvents 1.0 HTTP binding (binary + structured modes)
promtext    Prometheus text-exposition registry (counter/gauge/histogram)
httpsrv     Minimal routed HTTP server for sinks and metrics endpoints
httpclient  JSON/patch HTTP client with an injectable transport for tests
logs        Structured JSON logging
"""

from __future__ import annotations

__all__ = [
    "cloudevents",
    "httpclient",
    "httpsrv",
    "logs",
    "promtext",
    "timeutil",
]

__version__ = "0.1.0"
