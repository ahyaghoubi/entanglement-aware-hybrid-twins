"""Pure-Python short-horizon arrival-rate forecasters (docs/design.md#d2).

D2 describes a light forecasting layer feeding a KEDA external metric to
pre-scale 5-15 minutes ahead, sitting *on top of* the reactive KEDA
queue-depth trigger (the safety net), per *TokenScale*'s framing. This
module implements the predictor side only, in pure Python: the platform
runtime is standard-library only (no numpy/pandas/Prophet), so every model
below is written from its defining recurrence relations rather than
imported.

Every model shares one tiny interface (:class:`Forecaster`): ``fit(series)``
then ``predict(horizon_steps)``, returning one :class:`Prediction` per step
with a point forecast plus a lower/upper prediction-interval bound.

No number produced by this module (or by ``backtest.py``) is a measured
result on a real workload trace -- these are the forecasting mechanism under
test, not an evaluation claim (docs/evaluation.md, "Construct" threats:
guard against train/test leakage and against tuning the forecaster on the
same burst pattern it is evaluated on).
"""

from __future__ import annotations

import math
import statistics
from typing import Protocol, Sequence

__all__ = [
    "Forecaster",
    "HoltWinters",
    "ModelError",
    "MovingAverage",
    "Prediction",
    "SeasonalNaive",
]


class ModelError(ValueError):
    """Raised for pathological input series: too short, NaN, non-finite."""


class Prediction:
    """One forecast step: a point value plus a prediction-interval band."""

    __slots__ = ("value", "lower", "upper")

    def __init__(self, value: float, lower: float, upper: float) -> None:
        self.value = float(value)
        self.lower = float(lower)
        self.upper = float(upper)

    def __repr__(self) -> str:  # pragma: no cover - debug aid only
        return f"Prediction(value={self.value!r}, lower={self.lower!r}, upper={self.upper!r})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Prediction):
            return NotImplemented
        return (self.value, self.lower, self.upper) == (other.value, other.lower, other.upper)


class Forecaster(Protocol):
    """The common interface every model in this module implements."""

    def fit(self, series: Sequence[float]) -> "Forecaster": ...

    def predict(self, horizon_steps: int) -> list[Prediction]: ...


def _validate_series(series: Sequence[float], *, minimum_length: int, what: str) -> list[float]:
    """Reject pathological input: too short, non-numeric, NaN, or infinite.

    NaNs are rejected explicitly (never silently dropped or interpolated)
    because a forecaster that tolerated them could silently degrade without
    any signal in its output.
    """
    values = list(series)
    if len(values) < minimum_length:
        raise ModelError(f"{what} needs at least {minimum_length} points, got {len(values)}")
    numeric: list[float] = []
    for index, raw in enumerate(values):
        try:
            value = float(raw)
        except (TypeError, ValueError) as exc:
            raise ModelError(f"{what}[{index}] is not numeric: {raw!r}") from exc
        if math.isnan(value):
            raise ModelError(f"{what}[{index}] is NaN; forecasters reject NaNs explicitly")
        if math.isinf(value):
            raise ModelError(f"{what}[{index}] is infinite; forecasters reject non-finite values")
        numeric.append(value)
    return numeric


def _quantile(sorted_values: Sequence[float], q: float) -> float:
    """Linear-interpolation quantile (numpy's default 'linear' method)."""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = q * (len(sorted_values) - 1)
    lower_index = math.floor(position)
    upper_index = math.ceil(position)
    if lower_index == upper_index:
        return sorted_values[int(position)]
    fraction = position - lower_index
    return sorted_values[lower_index] + (sorted_values[upper_index] - sorted_values[lower_index]) * fraction


def _empirical_band(residuals: Sequence[float], interval: float) -> tuple[float, float]:
    """(lower_delta, upper_delta) from the signed in-sample residual quantiles.

    Not assumed symmetric: the ``(1-interval)/2`` and ``1-(1-interval)/2``
    quantiles of the raw signed residual distribution are used directly, so a
    skewed residual distribution produces a skewed interval.
    """
    if not residuals:
        return (0.0, 0.0)
    ordered = sorted(residuals)
    alpha = (1.0 - interval) / 2.0
    return (_quantile(ordered, alpha), _quantile(ordered, 1.0 - alpha))


def _normal_ppf(p: float) -> float:
    """Inverse CDF (quantile function) of the standard normal distribution.

    Peter Acklam's rational approximation (accurate to about 1.15e-9),
    reimplemented here to avoid a scipy/statistics.NormalDist-only dependency
    concern and keep the maths auditable in one place. Used to turn a nominal
    prediction-interval level into a z-multiplier for the approximate,
    normal-residual intervals in :class:`HoltWinters` and
    :class:`MovingAverage`.
    """
    if not 0.0 < p < 1.0:
        raise ValueError("p must be in (0, 1)")
    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    p_low = 0.02425
    p_high = 1 - p_low
    if p < p_low:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1
        )
    if p <= p_high:
        q = p - 0.5
        r = q * q
        return (
            (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
            / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)
        )
    q = math.sqrt(-2 * math.log(1 - p))
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
        (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1
    )


def _z_for_interval(interval: float) -> float:
    return _normal_ppf(0.5 + interval / 2.0)


class SeasonalNaive:
    """The honest floor baseline: ``forecast(h) = value[t - season_length]``,
    cycling through the last observed season for ``h > season_length``.

    Any model that cannot beat this on held-out data (see ``backtest.py``)
    is not worth the extra complexity (Hyndman & Athanasopoulos's standard
    cautionary baseline for seasonal series).

    Prediction interval: **empirical**, from the distribution of in-sample
    seasonal residuals ``value[t] - value[t - season_length]`` for every
    in-sample ``t``. No normality assumption -- the ``(1-interval)/2`` and
    ``1-(1-interval)/2`` quantiles of the signed residuals become additive
    offsets from the point forecast.
    """

    def __init__(self, season_length: int, interval: float = 0.8) -> None:
        if season_length < 1:
            raise ModelError("season_length must be >= 1")
        if not 0.0 < interval < 1.0:
            raise ModelError("interval must be in (0, 1)")
        self.season_length = season_length
        self.interval = interval
        self._series: list[float] = []
        self._band: tuple[float, float] = (0.0, 0.0)

    def fit(self, series: Sequence[float]) -> "SeasonalNaive":
        values = _validate_series(series, minimum_length=self.season_length + 1, what="series")
        self._series = values
        residuals = [values[i] - values[i - self.season_length] for i in range(self.season_length, len(values))]
        self._band = _empirical_band(residuals, self.interval)
        return self

    def predict(self, horizon_steps: int) -> list[Prediction]:
        if not self._series:
            raise ModelError("predict() called before fit()")
        if horizon_steps < 1:
            raise ModelError("horizon_steps must be >= 1")
        lower_delta, upper_delta = self._band
        n = len(self._series)
        predictions: list[Prediction] = []
        for h in range(1, horizon_steps + 1):
            index = n - self.season_length + ((h - 1) % self.season_length)
            point = self._series[index]
            predictions.append(Prediction(point, point + lower_delta, point + upper_delta))
        return predictions


class MovingAverage:
    """Trivial control: forecast = mean of the last ``window`` observations,
    held flat across the whole horizon.

    Prediction interval: residual standard deviation of the in-sample
    one-step-ahead rolling-mean errors, scaled by ``sqrt(h)`` -- the same
    normal-residual approximation as :class:`HoltWinters` (see its
    docstring for the caveat).
    """

    def __init__(self, window: int, interval: float = 0.8) -> None:
        if window < 1:
            raise ModelError("window must be >= 1")
        if not 0.0 < interval < 1.0:
            raise ModelError("interval must be in (0, 1)")
        self.window = window
        self.interval = interval
        self._series: list[float] = []
        self._residual_std = 0.0

    def fit(self, series: Sequence[float]) -> "MovingAverage":
        values = _validate_series(series, minimum_length=self.window, what="series")
        self._series = values
        residuals = [
            values[t] - (sum(values[t - self.window : t]) / self.window) for t in range(self.window, len(values))
        ]
        self._residual_std = statistics.stdev(residuals) if len(residuals) > 1 else 0.0
        return self

    def predict(self, horizon_steps: int) -> list[Prediction]:
        if not self._series:
            raise ModelError("predict() called before fit()")
        if horizon_steps < 1:
            raise ModelError("horizon_steps must be >= 1")
        point = sum(self._series[-self.window :]) / self.window
        z = _z_for_interval(self.interval)
        predictions: list[Prediction] = []
        for h in range(1, horizon_steps + 1):
            width = z * self._residual_std * math.sqrt(h)
            predictions.append(Prediction(point, point - width, point + width))
        return predictions


class HoltWinters:
    """Triple exponential smoothing (Holt-Winters), from the textbook
    recurrence relations (additive or multiplicative seasonality).

    Additive recurrence (``additive=True``), for level *l*, trend *b*,
    seasonal component *s* of period ``season_length`` = *L*, at time *t*::

        fitted_t = l[t-1] + b[t-1] + s[t-L]
        l[t] = alpha * (y[t] - s[t-L])     + (1 - alpha) * (l[t-1] + b[t-1])
        b[t] = beta  * (l[t] - l[t-1])     + (1 - beta)  * b[t-1]
        s[t] = gamma * (y[t] - l[t])       + (1 - gamma) * s[t-L]
        forecast(h) = l[t] + h * b[t] + s[t + h - L * ceil(h / L)]

    Multiplicative recurrence (``additive=False``) replaces the additive
    combinations of level/season with multiplicative ones (``y[t] / s[t-L]``,
    ``y[t] / l[t]``, ``(l[t] + h*b[t]) * s[...]``); it requires a strictly
    positive series (a zero would divide by zero), so ``fit`` rejects any
    non-positive value when ``additive=False`` -- one of the "guard against
    pathological inputs" cases this module documents.

    **Initialisation** (classic decomposition method, e.g. NIST Engineering
    Statistics Handbook 6.4.3.5): requires at least two full seasons
    (``2 * season_length`` points). Let *k* = ``len(series) // season_length``
    complete seasons and ``A[j]`` the mean of season *j*:

        l0 = A[0]
        b0 = (A[1] - A[0]) / L
        s0[i] = mean over j of (y[j*L + i] - A[j])           (additive)
        s0[i] = mean over j of (y[j*L + i] / A[j])            (multiplicative)

    The recurrence then runs from ``t = L`` to the end of the series,
    producing one in-sample fitted value and residual per step from
    ``t = L`` onward.

    **Prediction interval**: an explicitly-stated *approximation*, not a
    formal predictive interval -- the in-sample residuals are assumed
    approximately normal and homoscedastic, and the interval half-width
    widens with ``sqrt(h)`` (the usual random-walk-with-drift argument for
    how forecast-error variance accumulates over the horizon):
    ``width(h) = z(interval) * residual_std * sqrt(h)``, with ``z`` from the
    inverse normal CDF (:func:`_normal_ppf`). Real residuals from a
    triple-exponential-smoothing fit are rarely exactly normal or
    homoscedastic in practice, especially near a burst -- this is exactly why
    ``burst_guard.py`` exists as an independent, non-parametric safety net
    rather than trusting this interval through a spike.
    """

    def __init__(
        self,
        alpha: float,
        beta: float,
        gamma: float,
        season_length: int,
        additive: bool = True,
        interval: float = 0.8,
    ) -> None:
        for name, value in (("alpha", alpha), ("beta", beta), ("gamma", gamma)):
            if not 0.0 <= value <= 1.0:
                raise ModelError(f"{name} must be in [0, 1], got {value}")
        if season_length < 1:
            raise ModelError("season_length must be >= 1")
        if not 0.0 < interval < 1.0:
            raise ModelError("interval must be in (0, 1)")
        self.alpha = alpha
        self.beta = beta
        self.gamma = gamma
        self.season_length = season_length
        self.additive = additive
        self.interval = interval

        self._level = 0.0
        self._trend = 0.0
        self._seasonal: list[float] = []
        self._last_index = -1
        self._residual_std = 0.0
        self._fitted = False

    def fit(self, series: Sequence[float]) -> "HoltWinters":
        length = self.season_length
        minimum_length = 2 * length
        values = _validate_series(series, minimum_length=minimum_length, what="series")
        if not self.additive and any(value <= 0.0 for value in values):
            raise ModelError(
                "multiplicative Holt-Winters requires a strictly positive series "
                "(a zero or negative value would divide by zero in the recurrence)"
            )

        n = len(values)
        k = n // length
        season_avgs = [sum(values[j * length : (j + 1) * length]) / length for j in range(k)]
        level = season_avgs[0]
        trend = (season_avgs[1] - season_avgs[0]) / length

        seasonal = [0.0] * length
        for i in range(length):
            if self.additive:
                seasonal[i] = sum(values[j * length + i] - season_avgs[j] for j in range(k)) / k
            else:
                seasonal[i] = sum(values[j * length + i] / season_avgs[j] for j in range(k)) / k

        residuals: list[float] = []
        for t in range(length, n):
            y = values[t]
            s_prev = seasonal[t % length]
            if self.additive:
                fitted_t = level + trend + s_prev
                new_level = self.alpha * (y - s_prev) + (1 - self.alpha) * (level + trend)
            else:
                fitted_t = (level + trend) * s_prev
                new_level = self.alpha * (y / s_prev) + (1 - self.alpha) * (level + trend)
            new_trend = self.beta * (new_level - level) + (1 - self.beta) * trend
            if self.additive:
                new_season = self.gamma * (y - new_level) + (1 - self.gamma) * s_prev
            else:
                new_season = self.gamma * (y / new_level) + (1 - self.gamma) * s_prev

            seasonal[t % length] = new_season
            level, trend = new_level, new_trend
            residuals.append(y - fitted_t)

        self._level = level
        self._trend = trend
        self._seasonal = seasonal
        self._last_index = n - 1
        self._residual_std = statistics.stdev(residuals) if len(residuals) > 1 else 0.0
        self._fitted = True
        return self

    def predict(self, horizon_steps: int) -> list[Prediction]:
        if not self._fitted:
            raise ModelError("predict() called before fit()")
        if horizon_steps < 1:
            raise ModelError("horizon_steps must be >= 1")
        length = self.season_length
        z = _z_for_interval(self.interval)
        predictions: list[Prediction] = []
        for h in range(1, horizon_steps + 1):
            phase = (self._last_index + h) % length
            s = self._seasonal[phase]
            if self.additive:
                point = self._level + h * self._trend + s
            else:
                point = (self._level + h * self._trend) * s
            width = z * self._residual_std * math.sqrt(h)
            predictions.append(Prediction(point, point - width, point + width))
        return predictions
