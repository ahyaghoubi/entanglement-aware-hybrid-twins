"""The forecaster's HTTP surface (docs/design.md#d2).

Routes
------
``GET /metrics/arrival-rate``
    **KEDA ``metrics-api`` scaler-compatible.** Returns a JSON object with a
    single numeric field: ``{"value": <float>}``. A ``ScaledObject`` trigger
    reading it looks like::

        triggers:
          - type: metrics-api
            metadata:
              targetValue: "50"
              url: "http://forecaster.<namespace>.svc.cluster.local:8082/metrics/arrival-rate"
              valueLocation: "value"

    ``targetValue`` is the arrival rate (events/s, or whatever unit the
    observations are fed in) per desired replica -- standard HPA/KEDA
    external-metric semantics, tuned to the dispatcher's per-replica
    throughput. ``valueLocation`` is KEDA's dotted-path selector into the
    JSON body; ``"value"`` selects this endpoint's single top-level field.
    No ``method`` field: confirmed live 04/09/2026 against a real KEDA
    v2.20.1 installation that it selects where ``authenticationRef``
    credentials go (``header`` or ``query``), not the HTTP verb (the
    scaler always GETs) -- ``method: "GET"`` here in an earlier version of
    this docstring made ``keda-operator`` reject the ScaledObject outright
    (``parameter "method" value "GET" must be one of [header query]``).
    This endpoint needs no authentication, so the field is simply omitted.

``GET /forecast``
    Richer JSON for the EAC / operators:
    ``{"value", "lower", "upper", "horizon_seconds", "model",
    "burst_guard": {"state", "reason"}}`` -- the point forecast and band
    ``horizon_seconds`` ahead, the model name, and the burst guard's current
    state/reason.

``POST /observations``
    Feed one observed arrival-rate sample:
    ``{"timestamp": <epoch seconds or RFC 3339>, "value": <float>}``.
    ``timestamp`` is optional (defaults to the server clock). Triggers a
    refit once enough observations have accumulated.

``GET /healthz``
    Liveness (added automatically by ``ktwin_common.httpsrv.serve``).

``GET /metrics-prom``
    Prometheus text exposition: ``forecaster_predictions_total``,
    ``forecaster_burst_guard_active``, ``forecaster_last_error``,
    ``forecaster_predict_seconds``.

Burst-guard fallback
---------------------
Per docs/design.md's EAC burst-guard paragraph, while the guard is
``tripped`` both ``/metrics/arrival-rate`` and ``/forecast`` report the
**latest observed** arrival rate instead of the (currently distrusted)
model forecast -- defence in depth at the metric-source level. The
authoritative reactive floor remains KEDA's own
``ExpectedQueueConsumptionTime`` queue-depth trigger on the dispatcher tier
(docs/evaluation.md#baselines); this endpoint is a *feed* into the EAC's
decision, never the sole scaling signal.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ktwin_common.httpsrv import (
    Request,
    Response,
    Route,
    Server,
    empty_response,
    json_response,
    metrics_route,
    serve,
    text_response,
)
from ktwin_common.logs import get_logger
from ktwin_common.promtext import Registry
from ktwin_common.timeutil import Clock, SystemClock, parse_rfc3339

from .burst_guard import BurstGuard, BurstGuardState
from .models import Forecaster, ModelError, Prediction

__all__ = ["ForecasterEngine", "ForecasterServerConfig", "build_routes", "run"]

_log = get_logger(__name__)


@dataclass
class ForecasterServerConfig:
    """Configuration for one running forecaster instance.

    ``horizon_steps`` * ``step_seconds`` is how far ahead ``/forecast`` and
    ``/metrics/arrival-rate`` report (the D2 "5-15 min ahead" pre-scale
    window; both are configurable to fit a given observation cadence).
    ``min_observations`` gates the first refit (must be enough for the
    chosen model -- e.g. ``2 * season_length`` for Holt-Winters).
    ``refit_every`` batches refits (1 = refit on every observation).
    """

    model_factory: Callable[[], Forecaster]
    model_name: str
    step_seconds: float = 60.0
    horizon_steps: int = 5
    min_observations: int = 2
    max_observations: int = 10_000
    refit_every: int = 1
    burst_guard: BurstGuard = field(default_factory=BurstGuard)
    listen_host: str = "0.0.0.0"
    listen_port: int = 8082
    # The one Twin Interface this instance forecasts. Set, it answers
    # /forecast?interface=<other> with no forecast and refuses observations
    # for another interface, instead of serving one interface's series under
    # every name (campaign 1's forecaster ignored the parameter, 04/10/2026).
    interface: str | None = None

    def __post_init__(self) -> None:
        if self.step_seconds <= 0:
            raise ValueError("step_seconds must be > 0")
        if self.horizon_steps < 1:
            raise ValueError("horizon_steps must be >= 1")
        if self.min_observations < 1:
            raise ValueError("min_observations must be >= 1")
        if self.max_observations < self.min_observations:
            raise ValueError("max_observations must be >= min_observations")
        if self.refit_every < 1:
            raise ValueError("refit_every must be >= 1")

    @property
    def horizon_seconds(self) -> float:
        return self.step_seconds * self.horizon_steps


class ForecasterEngine:
    """The non-HTTP core: observation buffer, model refit, burst guard, metrics."""

    def __init__(
        self,
        config: ForecasterServerConfig,
        *,
        clock: Clock | None = None,
        registry: Registry | None = None,
    ) -> None:
        self.config = config
        self.clock = clock or SystemClock()
        self.registry = registry or Registry()

        self._observations: list[tuple[float, float]] = []  # (timestamp, value)
        self._latest_band: Prediction | None = None
        self._pending_one_step: Prediction | None = None
        self._observations_since_fit = 0
        self._last_error: str | None = None

        self.predictions_total = self.registry.counter(
            "forecaster_predictions_total", "forecasts served, by route", ["route"]
        )
        self.burst_guard_active = self.registry.gauge(
            "forecaster_burst_guard_active", "1 if the burst guard is tripped, else 0"
        )
        self.last_error_gauge = self.registry.gauge(
            "forecaster_last_error", "1 if the most recent refit errored, else 0"
        )
        self.predict_seconds = self.registry.histogram(
            "forecaster_predict_seconds",
            "wall time to fit+predict on an observation",
            buckets=(0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1.0),
        )
        self.burst_guard_active.set(0.0)
        self.last_error_gauge.set(0.0)

    @property
    def series(self) -> list[float]:
        """The observations on the declared ``step_seconds`` grid, newest
        last: one value per step back from the newest observation, each the
        latest observation at or before that instant.

        FOUND 05/10/2026 in the campaign 2 rehearsal (ADR-0033): the series
        used to be the observations as they arrived, but the EAC posts once
        per reconcile, 15 s plus jitter plus the reconcile itself (about
        16.5 s), so a 28-step season spanned about 460 s, not the 420 s it
        was declared as, and the forecast drifted late by a burst's ramp.
        """
        if not self._observations:
            return []
        step = self.config.step_seconds
        first, newest = self._observations[0][0], self._observations[-1][0]
        if newest <= first:
            # No elapsed time to place on a grid (one observation, or a
            # clock that did not advance): the arrival order is all there is.
            return [value for _timestamp, value in self._observations]
        out: list[float] = []
        index = len(self._observations) - 1
        slot = newest
        while slot >= first - 1e-9:
            while index > 0 and self._observations[index][0] > slot + 1e-9:
                index -= 1
            out.append(self._observations[index][1])
            slot -= step
        out.reverse()
        return out

    def add_observation(self, timestamp: float, value: float) -> None:
        """Record one observed arrival rate and, once due, refit the model.

        The *pending* one-step-ahead prediction (made from strictly-past
        data at the previous refit) is checked against the burst guard
        first -- the guard only ever judges a forecast against data it could
        not have seen.
        """
        if self._pending_one_step is not None:
            self.config.burst_guard.observe(value, self._pending_one_step)
        self.burst_guard_active.set(1.0 if self.config.burst_guard.state is BurstGuardState.TRIPPED else 0.0)

        self._observations.append((float(timestamp), float(value)))
        if len(self._observations) > self.config.max_observations:
            self._observations = self._observations[-self.config.max_observations :]
        self._observations_since_fit += 1

        if len(self._observations) < self.config.min_observations:
            return
        if self._observations_since_fit < self.config.refit_every:
            return
        self._refit()

    def _refit(self) -> None:
        started = time.perf_counter()
        try:
            model = self.config.model_factory()
            model.fit(self.series)
            predictions = model.predict(self.config.horizon_steps)
        except ModelError as exc:
            self._last_error = str(exc)
            self.last_error_gauge.set(1.0)
            _log.warning("forecaster refit failed", extra={"error": str(exc)})
            return
        finally:
            self.predict_seconds.observe(time.perf_counter() - started)

        self._latest_band = predictions[-1]
        self._pending_one_step = predictions[0]
        self._observations_since_fit = 0
        self._last_error = None
        self.last_error_gauge.set(0.0)

    def _latest_observed_value(self) -> float | None:
        return self._observations[-1][1] if self._observations else None

    def current_forecast(self) -> dict[str, Any]:
        """The ``/forecast`` payload; see the module docstring for the
        burst-guard fallback behaviour."""
        guard = self.config.burst_guard
        band = self._latest_band
        if guard.state is BurstGuardState.TRIPPED or band is None:
            observed = self._latest_observed_value()
            value = observed if observed is not None else 0.0
            payload = {
                "value": value,
                "lower": value,
                "upper": value,
                "horizon_seconds": self.config.horizon_seconds,
                "model": self.config.model_name if band is not None else "none (insufficient data)",
                "burst_guard": {"state": guard.state.value, "reason": guard.reason},
            }
        else:
            payload = {
                "value": band.value,
                "lower": band.lower,
                "upper": band.upper,
                "horizon_seconds": self.config.horizon_seconds,
                "model": self.config.model_name,
                "burst_guard": {"state": guard.state.value, "reason": guard.reason},
            }
        self.predictions_total.inc({"route": "forecast"})
        return payload

    def current_arrival_rate(self) -> float:
        payload = self.current_forecast()
        self.predictions_total.inc({"route": "arrival_rate"})
        return float(payload["value"])


def _parse_timestamp(raw: Any, clock: Clock) -> float:
    if raw is None:
        return clock.now()
    if isinstance(raw, str):
        return parse_rfc3339(raw)
    return float(raw)


def _handle_arrival_rate(engine: ForecasterEngine, _request: Request) -> Response:
    return json_response({"value": engine.current_arrival_rate()})


def _not_this_interface(engine: ForecasterEngine, asked: str | None) -> str | None:
    served = engine.config.interface
    if served is not None and asked and asked != served:
        return f"this forecaster serves {served!r}, not {asked!r}"
    return None


def _handle_forecast(engine: ForecasterEngine, request: Request) -> Response:
    reason = _not_this_interface(engine, request.query_one("interface"))
    if reason is not None:
        return json_response({"value": None, "lower": None, "upper": None, "horizon_seconds": None,
                              "model": "none", "reason": reason})
    return json_response(engine.current_forecast())


def _handle_observations(engine: ForecasterEngine, request: Request) -> Response:
    try:
        payload = request.json()
    except ValueError:
        return json_response({"error": "invalid JSON body"}, 400)
    if not isinstance(payload, dict) or "value" not in payload:
        return json_response({"error": "body must be a JSON object with a 'value' field"}, 400)
    reason = _not_this_interface(engine, payload.get("interface"))
    if reason is not None:
        return json_response({"error": reason}, 422)
    try:
        value = float(payload["value"])
    except (TypeError, ValueError):
        return json_response({"error": f"'value' is not numeric: {payload.get('value')!r}"}, 400)
    try:
        timestamp = _parse_timestamp(payload.get("timestamp"), engine.clock)
    except (TypeError, ValueError) as exc:
        return json_response({"error": f"invalid timestamp: {exc}"}, 400)

    engine.add_observation(timestamp, value)
    return empty_response(204)


def build_routes(engine: ForecasterEngine) -> list[Route]:
    """The forecaster's routes (see the module docstring for JSON shapes)."""
    return [
        Route("GET", "/metrics/arrival-rate", lambda req: _handle_arrival_rate(engine, req)),
        Route("GET", "/forecast", lambda req: _handle_forecast(engine, req)),
        Route("POST", "/observations", lambda req: _handle_observations(engine, req)),
        metrics_route(lambda: engine.registry.render(), Registry.CONTENT_TYPE, path="/metrics-prom"),
    ]


def run(config: ForecasterServerConfig) -> Server:
    """Build and start (but not block on) a forecaster server for ``config``."""
    engine = ForecasterEngine(config, clock=SystemClock())
    server = serve(build_routes(engine), host=config.listen_host, port=config.listen_port)
    return server.start()
