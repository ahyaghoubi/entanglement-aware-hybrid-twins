"""Optional D4 showcase: dependency-free online anomaly detection over a
twin's own recent numeric values (docs/design.md, "D4 -- AI-native Twin
Services": "one anomaly-detection service to illustrate D1 (ODTE degradation
as a trigger), not a core contribution").

**Honesty note**: this is a **lightweight statistical detector**, not a
trained ML model. Both detectors below are textbook streaming statistics --
an EWMA control chart (Roberts, *Technometrics* 1959) and a rolling
median/MAD modified z-score (Iglewicz & Hoaglin, *ASQC* 1993) -- computed
online in pure Python. Heavyweight ML training (autoencoders, isolation
forests, LSTMs) is explicitly out of scope per docs/design.md's "Out of
scope" list ("heavyweight ML training"); this module is the deliberately
cheap alternative the design doc itself calls a "showcase", not a
benchmarked detector, and no accuracy claim is made for it here.

Routes: ``POST /events`` (the CloudEvent sink -- a state-update event whose
``data`` contains the monitored numeric field, default name ``value``),
``GET /healthz`` (automatic), ``GET /metrics`` (Prometheus counters/gauges).
A malformed CloudEvent, or one missing the monitored field, returns 400 and
is counted; the service never crashes on one bad event.

Like ``echo_service``, the twin instance is read from the incoming
CloudEvent's ``source`` attribute, not ``subject`` -- the real KTWIN
dispatcher's own addressing convention (see ``odte_collector.server``'s
module docstring). The emitted anomaly event reuses ``source`` for that
same instance; its ``type`` (``ktwin.anomaly.detected``) is a distinct
alert namespace, not a PT/DT observation, so it does not follow the
``ktwin.real.``/``ktwin.virtual.`` convention.
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Sequence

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

__all__ = [
    "AnomalyService",
    "AnomalyServiceConfig",
    "Detector",
    "EwmaDetector",
    "MadZScoreDetector",
    "build_routes",
    "main",
]

_log = get_logger(__name__)


class Detector:
    """The interface both online detectors implement."""

    name: str

    def update(self, value: float) -> tuple[bool, float]:
        """Feed one value; return ``(is_anomaly, score)``."""
        raise NotImplementedError


class EwmaDetector(Detector):
    """An EWMA control chart (Roberts 1959) with a **robust scale estimate**:
    the level is an EWMA of the raw value, and the spread is an EWMA of the
    *absolute* deviation from the level (a streaming mean absolute
    deviation), converted to an approximate standard deviation by the usual
    factor ``sqrt(pi/2)`` (for an approximately normal in-control process,
    ``E[|X - mu|] = sigma * sqrt(2/pi)``).

    Absolute rather than squared deviations is the "robust" part: a
    squared-deviation EWMA variance is itself heavy-tailed and noisy at the
    alpha values needed for fast adaptation (one large deviation dominates
    it for several subsequent steps, inflating the false-positive rate on
    otherwise-stationary noise); the mean-absolute-deviation form is far
    less sensitive to that.

    A value is flagged when it deviates from the *pre-update* EWMA level by
    more than ``n_sigma`` scale units. Both statistics update *after*
    scoring, so a point's score never includes itself -- the same
    no-leakage discipline as the forecaster's walk-forward backtest.
    """

    name = "ewma"

    _MAD_TO_STD = math.sqrt(math.pi / 2.0)

    def __init__(self, alpha: float = 0.2, n_sigma: float = 4.0, warmup: int = 8) -> None:
        if not 0.0 < alpha <= 1.0:
            raise ValueError("alpha must be in (0, 1]")
        if n_sigma <= 0.0:
            raise ValueError("n_sigma must be > 0")
        if warmup < 1:
            raise ValueError("warmup must be >= 1")
        self.alpha = alpha
        self.n_sigma = n_sigma
        self.warmup = warmup
        self._level: float | None = None
        self._mad_ewma = 0.0
        self._n = 0

    def update(self, value: float) -> tuple[bool, float]:
        self._n += 1
        if self._level is None:
            self._level = value
            self._mad_ewma = 0.0
            return False, 0.0

        prior_level = self._level
        prior_scale = self._mad_ewma * self._MAD_TO_STD
        deviation = value - prior_level

        self._level = prior_level + self.alpha * deviation
        self._mad_ewma = self.alpha * abs(deviation) + (1 - self.alpha) * self._mad_ewma

        if self._n <= self.warmup or prior_scale == 0.0:
            return False, 0.0

        score = abs(deviation) / prior_scale
        return score > self.n_sigma, score


class MadZScoreDetector(Detector):
    """A rolling median / MAD (median absolute deviation) modified z-score
    (Iglewicz & Hoaglin 1993): robust to outliers *within* the reference
    window itself, unlike a rolling mean/stdev (one spike cannot drag the
    median the way it drags a mean).

    The score for each new value is computed against the *prior* window
    (before the new value is appended), for the same no-leakage reason as
    :class:`EwmaDetector`.
    """

    name = "mad_zscore"

    _MODIFIED_ZSCORE_CONSTANT = 0.6745  # standard normal 0.75 quantile

    def __init__(self, window: int = 20, threshold: float = 3.5, warmup: int | None = None) -> None:
        if window < 3:
            raise ValueError("window must be >= 3")
        if threshold <= 0.0:
            raise ValueError("threshold must be > 0")
        self.window = window
        self.threshold = threshold
        self.warmup = warmup if warmup is not None else max(3, window // 2)
        self._history: Deque[float] = deque(maxlen=window)

    def update(self, value: float) -> tuple[bool, float]:
        reference = list(self._history)
        self._history.append(value)
        if len(reference) < self.warmup:
            return False, 0.0

        median = statistics.median(reference)
        mad = statistics.median(abs(x - median) for x in reference)
        if mad == 0.0:
            # A near-constant window would otherwise divide by zero; fall
            # back to the mean absolute deviation (and a tiny floor if even
            # that is zero, i.e. a perfectly constant window).
            mad = statistics.mean(abs(x - median) for x in reference) or 1e-9

        score = abs(self._MODIFIED_ZSCORE_CONSTANT * (value - median) / mad)
        return score > self.threshold, score


@dataclass
class AnomalyServiceConfig:
    value_field: str = "value"
    detector: str = "both"  # "ewma" | "mad_zscore" | "both"
    ewma_alpha: float = 0.2
    ewma_n_sigma: float = 4.0
    ewma_warmup: int = 8
    mad_window: int = 20
    mad_threshold: float = 3.5
    mad_warmup: int | None = None
    sink_url: str | None = None
    sink_timeout: float = 5.0
    listen_host: str = "0.0.0.0"
    listen_port: int = 8091

    def __post_init__(self) -> None:
        if self.detector not in ("ewma", "mad_zscore", "both"):
            raise ValueError(f"detector must be 'ewma', 'mad_zscore' or 'both', got {self.detector!r}")
        if self.sink_timeout <= 0.0:
            raise ValueError("sink_timeout must be > 0")


class AnomalyService:
    """The non-HTTP core: per-instance detectors, metrics, forwarding."""

    def __init__(
        self,
        config: AnomalyServiceConfig,
        *,
        clock: Clock | None = None,
        transport: Transport | None = None,
        registry: Registry | None = None,
    ) -> None:
        self.config = config
        self.clock = clock or SystemClock()
        self._transport = transport or UrllibTransport()
        self.registry = registry or Registry()
        self._detectors: dict[str, dict[str, Detector]] = {}

        self.events_received = self.registry.counter(
            "anomaly_events_received_total", "state-update CloudEvents received"
        )
        self.events_malformed = self.registry.counter(
            "anomaly_events_malformed_total", "malformed or unmonitorable CloudEvents rejected (400)"
        )
        self.anomalies_flagged = self.registry.counter(
            "anomaly_flagged_total", "anomalies flagged, by detector", ["detector"]
        )
        self.forward_errors = self.registry.counter("anomaly_forward_errors_total", "downstream sink POST failures")
        self.last_score = self.registry.gauge(
            "anomaly_last_score", "most recent anomaly score, by twin instance and detector", ["twin_instance", "detector"]
        )

    def _detectors_for(self, instance: str) -> dict[str, Detector]:
        detectors = self._detectors.get(instance)
        if detectors is None:
            detectors = {}
            if self.config.detector in ("ewma", "both"):
                detectors["ewma"] = EwmaDetector(
                    alpha=self.config.ewma_alpha, n_sigma=self.config.ewma_n_sigma, warmup=self.config.ewma_warmup
                )
            if self.config.detector in ("mad_zscore", "both"):
                detectors["mad_zscore"] = MadZScoreDetector(
                    window=self.config.mad_window, threshold=self.config.mad_threshold, warmup=self.config.mad_warmup
                )
            self._detectors[instance] = detectors
        return detectors

    def handle_event(self, event: CloudEvent) -> list[CloudEvent]:
        """Process one state-update CloudEvent. Returns zero or more anomaly
        CloudEvents (one per detector that flagged this value). Raises
        :class:`ValueError` if the monitored field is missing or non-numeric
        -- the HTTP layer turns that into a 400."""
        self.events_received.inc()
        instance = event.source or "unknown"
        data = event.data_dict()
        if self.config.value_field not in data:
            raise ValueError(f"event data has no {self.config.value_field!r} field to monitor")
        try:
            value = float(data[self.config.value_field])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{self.config.value_field!r} is not numeric: {data[self.config.value_field]!r}") from exc

        anomalies: list[CloudEvent] = []
        for name, detector in self._detectors_for(instance).items():
            is_anomaly, score = detector.update(value)
            self.last_score.set(score, {"twin_instance": instance, "detector": name})
            if is_anomaly:
                self.anomalies_flagged.inc({"detector": name})
                anomalies.append(self._build_anomaly_event(instance, name, value, score, event))
        return anomalies

    def _build_anomaly_event(
        self, instance: str, detector_name: str, value: float, score: float, source_event: CloudEvent
    ) -> CloudEvent:
        return CloudEvent(
            id=str(uuid.uuid4()),
            source=instance,
            type="ktwin.anomaly.detected",
            time=self.clock.now(),
            data={
                "twin_instance": instance,
                "detector": detector_name,
                "value": value,
                "score": score,
                "value_field": self.config.value_field,
                "source_event_id": source_event.id,
            },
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
            return False
        return True


def _handle_state_update(service: AnomalyService, request: Request) -> Response:
    try:
        event = from_http(request.headers, request.body)
    except CloudEventError as exc:
        service.events_malformed.inc()
        _log.warning("malformed cloudevent rejected", extra={"error": str(exc)})
        return json_response({"error": str(exc)}, 400)

    try:
        anomalies = service.handle_event(event)
    except ValueError as exc:
        service.events_malformed.inc()
        _log.warning("event missing/invalid monitored field", extra={"error": str(exc)})
        return json_response({"error": str(exc)}, 400)

    forwarded = sum(1 for anomaly_event in anomalies if service.forward(anomaly_event))

    if not anomalies:
        return empty_response(204)
    return json_response(
        {
            "anomalies": [{"detector": e.data_dict()["detector"], "score": e.data_dict()["score"]} for e in anomalies],
            "forwarded": forwarded,
        }
    )


def build_routes(service: AnomalyService) -> list[Route]:
    """The anomaly service's routes (see the module docstring)."""
    return [
        Route("POST", "/events", lambda req: _handle_state_update(service, req)),
        metrics_route(lambda: service.registry.render(), Registry.CONTENT_TYPE),
    ]


def run(config: AnomalyServiceConfig) -> Server:
    """Build and start (but not block on) an anomaly service server for ``config``."""
    service = AnomalyService(config, clock=SystemClock())
    server = serve(build_routes(service), host=config.listen_host, port=config.listen_port)
    return server.start()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m twin_services.anomaly_service",
        description="Optional D4 showcase: lightweight statistical anomaly detection over a twin's "
        "own recent values (docs/design.md; not a trained ML model).",
    )
    parser.add_argument("--port", type=int, default=8091)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--value-field", default="value")
    parser.add_argument("--detector", choices=["ewma", "mad_zscore", "both"], default="both")
    parser.add_argument("--ewma-alpha", type=float, default=0.2)
    parser.add_argument("--ewma-n-sigma", type=float, default=4.0)
    parser.add_argument("--mad-window", type=int, default=20)
    parser.add_argument("--mad-threshold", type=float, default=3.5)
    parser.add_argument("--sink-url", default=None)
    args = parser.parse_args(argv)

    configure()
    config = AnomalyServiceConfig(
        value_field=args.value_field,
        detector=args.detector,
        ewma_alpha=args.ewma_alpha,
        ewma_n_sigma=args.ewma_n_sigma,
        mad_window=args.mad_window,
        mad_threshold=args.mad_threshold,
        sink_url=args.sink_url,
        listen_host=args.host,
        listen_port=args.port,
    )
    service = AnomalyService(config, clock=SystemClock())
    server = serve(build_routes(service), host=config.listen_host, port=config.listen_port)
    _log.info(
        "anomaly twin service starting", extra={"host": config.listen_host, "port": config.listen_port, "detector": args.detector}
    )
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
