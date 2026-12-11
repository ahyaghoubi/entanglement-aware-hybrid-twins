"""Tests for the forecaster package (docs/design.md#d2).

These lock recurrence correctness against hand-constructed series where the
expected forecast is analytically obvious, the walk-forward backtest's
no-leakage guarantee, and the burst guard's dwell-gated (non-chattering)
state machine.
"""

from __future__ import annotations

import json
import math
import random
import urllib.error
import urllib.request

import pytest

from ktwin_common.httpsrv import serve
from ktwin_common.timeutil import FixedClock

from forecaster.backtest import backtest
from forecaster.burst_guard import BurstGuard, BurstGuardState
from forecaster.models import (
    HoltWinters,
    ModelError,
    MovingAverage,
    Prediction,
    SeasonalNaive,
)
from forecaster.server import ForecasterEngine, ForecasterServerConfig, build_routes

# --------------------------------------------------------------------------- #
# models: recurrence correctness on hand-constructed series
# --------------------------------------------------------------------------- #


def test_holtwinters_tracks_a_pure_linear_trend_exactly() -> None:
    """season_length=1 degenerates Holt-Winters to Holt's linear-trend
    method; alpha=1, beta=1, gamma=0 makes level/trend track the series
    exactly (derivable from the recurrence relations: new_level = y_t and
    new_trend = y_t - y_{t-1} at every step), so a noiseless linear series
    is forecast exactly -- the "analytically obvious" check."""
    values = [10.0 + 2.0 * i for i in range(20)]
    model = HoltWinters(alpha=1.0, beta=1.0, gamma=0.0, season_length=1)
    model.fit(values)
    predictions = model.predict(5)
    expected = [values[-1] + 2.0 * h for h in range(1, 6)]
    for prediction, exp in zip(predictions, expected):
        assert prediction.value == pytest.approx(exp)


def test_seasonal_naive_is_exact_on_a_pure_seasonal_pattern() -> None:
    pattern = [1.0, 2.0, 3.0, 4.0]
    values = pattern * 10
    model = SeasonalNaive(season_length=4)
    model.fit(values)
    predictions = model.predict(8)
    expected = (pattern * 3)[:8]
    for prediction, exp in zip(predictions, expected):
        assert prediction.value == pytest.approx(exp)
        # Noiseless pattern -> zero in-sample seasonal residuals -> zero-width band.
        assert prediction.lower == pytest.approx(exp)
        assert prediction.upper == pytest.approx(exp)


def test_all_models_forecast_a_constant_series_flat() -> None:
    values = [5.0] * 30
    for model in (
        SeasonalNaive(season_length=5),
        HoltWinters(alpha=0.3, beta=0.1, gamma=0.1, season_length=5),
        MovingAverage(window=5),
    ):
        model.fit(values)
        for prediction in model.predict(6):
            assert prediction.value == pytest.approx(5.0, abs=1e-6)
            assert prediction.lower == pytest.approx(5.0, abs=1e-6)
            assert prediction.upper == pytest.approx(5.0, abs=1e-6)


# --------------------------------------------------------------------------- #
# models: interval coverage, error cases
# --------------------------------------------------------------------------- #


def test_holtwinters_interval_coverage_is_in_a_sane_range() -> None:
    """Not a formal guarantee (the interval is an explicitly-approximate,
    normal-residual construction -- see HoltWinters's docstring), so this
    only checks coverage lands in a wide sanity band around the nominal 80%,
    not an exact value."""
    rng = random.Random(42)
    season = 10
    series = [
        50.0 + 5.0 * math.sin(2 * math.pi * (i % season) / season) + rng.gauss(0, 1.0) for i in range(300)
    ]
    result = backtest(
        series,
        lambda: HoltWinters(alpha=0.4, beta=0.05, gamma=0.2, season_length=season, interval=0.8),
        train_fraction=0.6,
        horizon=5,
    )
    assert 0.5 <= result.coverage <= 1.0
    assert result.mae >= 0.0
    assert result.rmse >= result.mae * 0.0  # rmse >= 0, trivially, kept explicit for readability


def test_models_reject_short_series() -> None:
    with pytest.raises(ModelError):
        SeasonalNaive(season_length=10).fit([1.0, 2.0, 3.0])
    with pytest.raises(ModelError):
        HoltWinters(alpha=0.3, beta=0.1, gamma=0.1, season_length=10).fit([1.0] * 15)
    with pytest.raises(ModelError):
        MovingAverage(window=10).fit([1.0, 2.0])


def test_models_reject_nan_values() -> None:
    series = [1.0, 2.0, float("nan"), 4.0, 5.0, 6.0]
    for model in (SeasonalNaive(season_length=2), MovingAverage(window=2)):
        with pytest.raises(ModelError):
            model.fit(series)
    with pytest.raises(ModelError):
        HoltWinters(alpha=0.3, beta=0.1, gamma=0.1, season_length=2).fit(series * 2)


def test_holtwinters_multiplicative_rejects_non_positive_values() -> None:
    values = [0.0] + [float(i + 1) for i in range(19)]
    with pytest.raises(ModelError):
        HoltWinters(alpha=0.3, beta=0.1, gamma=0.1, season_length=2, additive=False).fit(values)


def test_models_reject_predict_before_fit() -> None:
    with pytest.raises(ModelError):
        SeasonalNaive(season_length=2).predict(1)
    with pytest.raises(ModelError):
        HoltWinters(alpha=0.3, beta=0.1, gamma=0.1, season_length=2).predict(1)
    with pytest.raises(ModelError):
        MovingAverage(window=2).predict(1)


# --------------------------------------------------------------------------- #
# backtest: MAPE zero-handling, no leakage
# --------------------------------------------------------------------------- #


def test_backtest_mape_zero_handling_and_smape() -> None:
    values = [0.0, 10.0] * 40
    result = backtest(values, lambda: SeasonalNaive(season_length=2), train_fraction=0.5, horizon=4)
    assert result.mape_excluded_zero_actuals > 0
    if result.mape is not None:
        assert result.mape >= 0.0
    assert 0.0 <= result.smape <= 200.0


def test_backtest_mape_is_none_when_every_actual_is_zero() -> None:
    values = [0.0] * 40
    result = backtest(values, lambda: MovingAverage(window=3), train_fraction=0.5, horizon=4)
    assert result.mape is None
    assert result.mape_excluded_zero_actuals == result.n_forecasts


class _RecordingModel:
    """Wraps :class:`SeasonalNaive` but records the exact series it was fit
    on, so the walk-forward backtest's no-leakage property is directly
    assertable rather than inferred from metrics."""

    def __init__(self, season_length: int, sink: list[list[float]]) -> None:
        self._inner = SeasonalNaive(season_length=season_length)
        self._sink = sink

    def fit(self, series):  # type: ignore[no-untyped-def]
        self._sink.append(list(series))
        self._inner.fit(series)
        return self

    def predict(self, horizon_steps: int):  # type: ignore[no-untyped-def]
        return self._inner.predict(horizon_steps)


def test_walk_forward_backtest_has_no_leakage() -> None:
    values = [float(i % 7) for i in range(100)]
    recorded: list[list[float]] = []
    result = backtest(
        values,
        lambda: _RecordingModel(season_length=7, sink=recorded),
        train_fraction=0.5,
        horizon=5,
    )
    train_size = int(len(values) * 0.5)
    expected_origins = list(range(train_size, len(values) - 5 + 1, 5))
    assert len(recorded) == len(expected_origins) == result.n_origins
    for fitted_series, origin in zip(recorded, expected_origins):
        # The model never saw a single point at or beyond its origin.
        assert fitted_series == values[:origin]


# --------------------------------------------------------------------------- #
# burst guard: dwell gating, no chattering
# --------------------------------------------------------------------------- #


def test_burst_guard_trips_only_after_trip_dwell_and_releases_after_release_dwell() -> None:
    guard = BurstGuard(trip_threshold=0.0, trip_dwell=3, release_dwell=2)
    band = Prediction(value=10.0, lower=8.0, upper=12.0)
    breach, in_band = 20.0, 10.0

    assert guard.state is BurstGuardState.ARMED
    guard.observe(breach, band)
    guard.observe(breach, band)
    assert guard.state is BurstGuardState.ARMED  # only 2 of 3 needed breaches
    guard.observe(breach, band)
    assert guard.state is BurstGuardState.TRIPPED
    assert "queue-depth floor" in guard.reason

    guard.observe(in_band, band)
    assert guard.state is BurstGuardState.TRIPPED  # only 1 of 2 needed in-band samples
    guard.observe(in_band, band)
    assert guard.state is BurstGuardState.ARMED
    assert "re-armed" in guard.reason


def test_burst_guard_does_not_chatter_on_alternating_input() -> None:
    guard = BurstGuard(trip_threshold=0.0, trip_dwell=2, release_dwell=2)
    band = Prediction(value=10.0, lower=8.0, upper=12.0)
    for _ in range(20):
        guard.observe(20.0, band)  # breach
        assert guard.state is BurstGuardState.ARMED  # never 2 consecutive breaches
        guard.observe(10.0, band)  # in band
        assert guard.state is BurstGuardState.ARMED


def test_burst_guard_respects_trip_threshold_tolerance() -> None:
    guard = BurstGuard(trip_threshold=5.0, trip_dwell=1, release_dwell=1)
    band = Prediction(value=10.0, lower=8.0, upper=12.0)
    guard.observe(13.0, band)  # 1 unit outside the band, within the 5-unit tolerance
    assert guard.state is BurstGuardState.ARMED
    guard.observe(20.0, band)  # 8 units outside the band, exceeds tolerance
    assert guard.state is BurstGuardState.TRIPPED


# --------------------------------------------------------------------------- #
# HTTP surface, over a real socket
# --------------------------------------------------------------------------- #


def test_forecaster_http_surface_over_real_socket() -> None:
    config = ForecasterServerConfig(
        model_factory=lambda: SeasonalNaive(season_length=4),
        model_name="seasonal_naive",
        step_seconds=1.0,
        horizon_steps=2,
        min_observations=8,
        burst_guard=BurstGuard(trip_dwell=2, release_dwell=2),
        listen_host="127.0.0.1",
        listen_port=0,
    )
    engine = ForecasterEngine(config, clock=FixedClock(0.0))

    with serve(build_routes(engine), host=config.listen_host, port=config.listen_port) as server:
        base = f"http://127.0.0.1:{server.port}"
        pattern = [1.0, 2.0, 3.0, 4.0] * 3
        for i, value in enumerate(pattern):
            body = json.dumps({"timestamp": float(i), "value": value}).encode()
            request = urllib.request.Request(
                f"{base}/observations", data=body, headers={"Content-Type": "application/json"}, method="POST"
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                assert response.status == 204

        # KEDA metrics-api-compatible shape: a bare {"value": <float>} object.
        with urllib.request.urlopen(f"{base}/metrics/arrival-rate", timeout=5) as response:
            payload = json.loads(response.read())
        assert set(payload.keys()) == {"value"}
        assert isinstance(payload["value"], (int, float))

        with urllib.request.urlopen(f"{base}/forecast", timeout=5) as response:
            forecast = json.loads(response.read())
        for key in ("value", "lower", "upper", "horizon_seconds", "model", "burst_guard"):
            assert key in forecast
        assert set(forecast["burst_guard"].keys()) == {"state", "reason"}
        assert forecast["burst_guard"]["state"] in ("armed", "tripped")
        assert forecast["horizon_seconds"] == pytest.approx(2.0)

        with urllib.request.urlopen(f"{base}/healthz", timeout=5) as response:
            assert response.status == 200

        with urllib.request.urlopen(f"{base}/metrics-prom", timeout=5) as response:
            text = response.read().decode()
        assert "forecaster_predictions_total" in text
        assert "forecaster_burst_guard_active" in text
        assert "forecaster_last_error" in text
        assert "forecaster_predict_seconds" in text


def test_forecaster_observations_endpoint_rejects_malformed_body() -> None:
    config = ForecasterServerConfig(
        model_factory=lambda: SeasonalNaive(season_length=4),
        model_name="seasonal_naive",
        min_observations=4,
        listen_host="127.0.0.1",
        listen_port=0,
    )
    engine = ForecasterEngine(config, clock=FixedClock(0.0))

    with serve(build_routes(engine), host=config.listen_host, port=config.listen_port) as server:
        base = f"http://127.0.0.1:{server.port}"
        for bad_body in (b"not json", b'{"no_value": 1}', b'{"value": "not-a-number"}'):
            request = urllib.request.Request(
                f"{base}/observations", data=bad_body, headers={"Content-Type": "application/json"}, method="POST"
            )
            try:
                urllib.request.urlopen(request, timeout=5)
                assert False, f"expected HTTPError for {bad_body!r}"
            except urllib.error.HTTPError as exc:
                assert exc.code == 400
                exc.close()  # an HTTPError holds the response socket open

        # still serving afterwards
        with urllib.request.urlopen(f"{base}/healthz", timeout=5) as response:
            assert response.status == 200


def test_a_forecaster_serves_only_the_interface_it_declares() -> None:
    """Campaign 1's forecaster ignored ?interface= and was never fed; one
    declared interface, and no forecast under any other name."""
    from ktwin_common.httpsrv import Request
    from forecaster.models import MovingAverage

    config = ForecasterServerConfig(
        model_factory=lambda: MovingAverage(window=2), model_name="moving_average",
        min_observations=2, interface="ngsi-ld-city-parkingspot",
    )
    engine = ForecasterEngine(config, clock=FixedClock(0.0))
    routes = {(r.method, r.path): r.handler for r in build_routes(engine)}
    observe = routes[("POST", "/observations")]
    forecast = routes[("GET", "/forecast")]

    def post(body: dict):
        return observe(Request(method="POST", path="/observations", body=json.dumps(body).encode()))

    assert post({"interface": "ngsi-ld-city-device", "value": 99.0}).status == 422
    for t, v in ((1.0, 10.0), (2.0, 12.0), (3.0, 14.0)):
        assert post({"interface": "ngsi-ld-city-parkingspot", "value": v, "timestamp": t}).status == 204
    ours = json.loads(forecast(Request(method="GET", path="/forecast",
                                       query={"interface": ["ngsi-ld-city-parkingspot"]})).body)
    other = json.loads(forecast(Request(method="GET", path="/forecast",
                                        query={"interface": ["ngsi-ld-city-device"]})).body)
    assert ours["value"] is not None
    assert other["value"] is None and "serves 'ngsi-ld-city-parkingspot'" in other["reason"]


def test_series_sits_on_the_declared_step_grid_whatever_the_arrival_spacing() -> None:
    """Campaign 2 rehearsal, 05/10/2026: the EAC posts every ~16.5 s (15 s
    period plus jitter plus the reconcile), and a series taken in arrival
    order stretched a 28-step season from 420 s to about 460 s."""
    config = ForecasterServerConfig(
        model_factory=lambda: SeasonalNaive(season_length=4),
        model_name="seasonal_naive",
        step_seconds=15.0,
        horizon_steps=1,
        min_observations=1000,  # no refit; only the grid is under test
        burst_guard=BurstGuard(trip_dwell=2, release_dwell=2),
        listen_host="127.0.0.1",
        listen_port=0,
    )
    engine = ForecasterEngine(config, clock=FixedClock(0.0))
    for i in range(10):
        engine.add_observation(16.5 * i, 16.5 * i)  # value = its own timestamp
    series = engine.series
    newest = 16.5 * 9
    assert len(series) == int(newest // 15) + 1
    # Each grid point holds the latest observation at or before it.
    for k, value in enumerate(reversed(series)):
        slot = newest - 15 * k
        assert value <= slot and slot - value < 16.5
