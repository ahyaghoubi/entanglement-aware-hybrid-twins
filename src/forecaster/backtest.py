"""Walk-forward backtesting with a strict train/test split (docs/evaluation.md
"Construct" threats: "the forecaster is trained offline -- guard against
train/test leakage and against tuning it to the same burst pattern it is
evaluated on").

:func:`backtest` never lets a model see a value it is about to be scored
against: at each walk-forward origin the model is *refit from scratch* on
``series[:origin]`` only, then scored against the held-out
``series[origin:origin+horizon]``. Origins advance by ``step`` (default:
``horizon``, i.e. non-overlapping held-out windows) so no held-out point is
scored twice from the same fit.

This module is importable (:func:`backtest`, :func:`compare`) and
CLI-runnable: ``python3 -m forecaster.backtest --input series.csv --model
holtwinters --train-fraction 0.7``.

No number this module prints is a measured claim about forecast quality on
a real workload trace -- it is a diagnostic over whatever series is
supplied, nothing more (docs/evaluation.md).
"""

from __future__ import annotations

import argparse
import csv
import math
import statistics
import sys
from dataclasses import dataclass
from typing import Callable, Sequence

from .models import Forecaster, HoltWinters, ModelError, MovingAverage, SeasonalNaive

__all__ = ["BacktestMetrics", "backtest", "compare", "format_table", "main"]

ModelFactory = Callable[[], Forecaster]


@dataclass(frozen=True)
class BacktestMetrics:
    """Walk-forward backtest metrics for one model on one series.

    ``mape`` (mean absolute percentage error) is computed with **zero-safe
    handling**: any held-out actual equal to ``0.0`` is *excluded* from the
    MAPE average (its percentage error is undefined -- division by zero),
    and ``mape_excluded_zero_actuals`` records how many held-out points were
    dropped for that reason. If every held-out actual was zero, ``mape`` is
    ``None``. ``smape`` (symmetric MAPE, bounded in ``[0, 200]``%, defined
    even when the actual is zero as long as the forecast is not also
    exactly zero) is always reported alongside as the zero-tolerant
    alternative -- prefer it over ``mape`` for arrival-rate series that can
    legitimately be zero.

    ``coverage`` is the fraction of held-out actuals that fell inside their
    predicted ``[lower, upper]`` band.
    """

    n_origins: int
    n_forecasts: int
    mae: float
    rmse: float
    mape: float | None
    mape_excluded_zero_actuals: int
    smape: float
    coverage: float
    nominal_interval: float | None = None


def backtest(
    series: Sequence[float],
    model_factory: ModelFactory,
    train_fraction: float,
    horizon: int,
    *,
    step: int | None = None,
) -> BacktestMetrics:
    """Walk-forward backtest of ``model_factory()`` on ``series``.

    ``train_fraction`` in (0, 1) sets the size of the initial training
    window; the first walk-forward origin is
    ``floor(len(series) * train_fraction)``. ``horizon`` is the forecast
    length scored at each origin. ``step`` (default ``horizon``, i.e.
    non-overlapping held-out windows) is how far the origin advances between
    walk-forward folds.

    No leakage: ``model_factory()`` is called fresh at every origin, and
    ``model.fit(...)`` is given exactly ``series[:origin]`` -- never any
    value at or beyond ``origin``.
    """
    values = list(series)
    n = len(values)
    if not 0.0 < train_fraction < 1.0:
        raise ValueError("train_fraction must be in (0, 1)")
    if horizon < 1:
        raise ValueError("horizon must be >= 1")
    step = horizon if step is None else step
    if step < 1:
        raise ValueError("step must be >= 1")

    train_size = int(n * train_fraction)
    if train_size < 1:
        raise ValueError("train_fraction too small: no training data")
    if train_size + horizon > n:
        raise ValueError(
            f"series too short for train_fraction={train_fraction} and horizon={horizon}: "
            f"need at least {train_size + horizon} points, got {n}"
        )

    absolute_errors: list[float] = []
    squared_errors: list[float] = []
    percentage_errors: list[float] = []
    symmetric_percentage_errors: list[float] = []
    zero_actual_count = 0
    in_band_count = 0
    total_forecasts = 0
    n_origins = 0
    nominal_interval: float | None = None

    origin = train_size
    while origin + horizon <= n:
        model = model_factory()
        train_series = values[:origin]  # strictly the past: origin's fit never sees series[origin:]
        model.fit(train_series)
        nominal_interval = getattr(model, "interval", nominal_interval)
        predictions = model.predict(horizon)
        actuals = values[origin : origin + horizon]

        for actual, prediction in zip(actuals, predictions):
            error = actual - prediction.value
            absolute_errors.append(abs(error))
            squared_errors.append(error * error)
            if actual == 0.0:
                zero_actual_count += 1
            else:
                percentage_errors.append(abs(error) / abs(actual) * 100.0)
            denominator = abs(actual) + abs(prediction.value)
            symmetric_percentage_errors.append(abs(error) / (denominator / 2.0) * 100.0 if denominator > 0.0 else 0.0)
            if prediction.lower <= actual <= prediction.upper:
                in_band_count += 1
            total_forecasts += 1

        n_origins += 1
        origin += step

    if total_forecasts == 0:
        raise ValueError("no walk-forward folds produced; series too short for these parameters")

    return BacktestMetrics(
        n_origins=n_origins,
        n_forecasts=total_forecasts,
        mae=statistics.mean(absolute_errors),
        rmse=math.sqrt(statistics.mean(squared_errors)),
        mape=statistics.mean(percentage_errors) if percentage_errors else None,
        mape_excluded_zero_actuals=zero_actual_count,
        smape=statistics.mean(symmetric_percentage_errors),
        coverage=in_band_count / total_forecasts,
        nominal_interval=nominal_interval,
    )


def compare(
    series: Sequence[float],
    factories: dict[str, ModelFactory],
    train_fraction: float,
    horizon: int,
    *,
    step: int | None = None,
) -> dict[str, BacktestMetrics]:
    """Run :func:`backtest` for each named model factory on the same series."""
    return {
        name: backtest(series, factory, train_fraction, horizon, step=step) for name, factory in factories.items()
    }


def format_table(results: dict[str, BacktestMetrics]) -> str:
    """Render a :func:`compare` result as a fixed-width text table."""
    headers = ["model", "n_origins", "n_forecasts", "mae", "rmse", "mape", "smape", "coverage"]
    rows = [headers]
    for name, metrics in results.items():
        rows.append(
            [
                name,
                str(metrics.n_origins),
                str(metrics.n_forecasts),
                f"{metrics.mae:.4f}",
                f"{metrics.rmse:.4f}",
                f"{metrics.mape:.2f}%" if metrics.mape is not None else "n/a",
                f"{metrics.smape:.2f}%",
                f"{metrics.coverage:.3f}",
            ]
        )
    widths = [max(len(row[i]) for row in rows) for i in range(len(headers))]
    return "\n".join("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)) for row in rows)


def _is_number(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return False


def _read_series(path: str) -> list[float]:
    """Read one numeric column from a CSV file.

    A header row (any non-numeric first row) is detected and skipped; if a
    column named ``value`` exists it is used, otherwise the last column is.
    Headerless files are read as a single column of floats.
    """
    with open(path, newline="", encoding="utf-8") as handle:
        rows = [row for row in csv.reader(handle) if row]
    if not rows:
        raise ValueError(f"{path!r} is empty")

    header = rows[0]
    start = 0
    column = 0
    if any(not _is_number(cell) for cell in header):
        lowered = [cell.strip().lower() for cell in header]
        column = lowered.index("value") if "value" in lowered else len(header) - 1
        start = 1

    return [float(row[column]) for row in rows[start:]]


def synthetic_series(
    length: int = 720,
    season_length: int = 60,
    *,
    level: float = 40.0,
    amplitude: float = 20.0,
    noise: float = 3.0,
    seed: int = 42,
) -> list[float]:
    """A seeded, obviously-synthetic arrival-rate series for smoke-running the CLI.

    This exists so ``make forecast-backtest`` is self-contained on a machine
    with no traces downloaded yet. It is a sine season plus a small trend plus
    Gaussian noise: useful for checking the pipeline runs and the table renders,
    and useless as evidence about forecast quality. Real evaluation uses the
    per-request/per-second traces named in docs/evaluation.md, split
    walk-forward with held-out data (ADR-0011's leakage discipline).
    """
    import math
    import random

    rng = random.Random(seed)
    out: list[float] = []
    for index in range(length):
        seasonal = amplitude * math.sin(2 * math.pi * (index % season_length) / season_length)
        trend = 0.01 * index
        out.append(max(0.0, level + seasonal + trend + rng.gauss(0.0, noise)))
    return out


def _build_factory(name: str, args: argparse.Namespace) -> ModelFactory:
    if name == "seasonal_naive":
        return lambda: SeasonalNaive(season_length=args.season, interval=args.interval)
    if name == "moving_average":
        return lambda: MovingAverage(window=args.window or args.season, interval=args.interval)
    if name == "holtwinters":
        return lambda: HoltWinters(
            alpha=args.alpha,
            beta=args.beta,
            gamma=args.gamma,
            season_length=args.season,
            additive=not args.multiplicative,
            interval=args.interval,
        )
    raise ValueError(f"unknown model {name!r}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m forecaster.backtest",
        description="Walk-forward backtest of the forecaster models (docs/evaluation.md); prints a "
        "comparison table, never a claimed measured result.",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--input", help="CSV file with one numeric value per row (optional header)")
    source.add_argument(
        "--synthetic",
        nargs="?",
        type=int,
        const=720,
        metavar="LENGTH",
        help="run on a seeded synthetic series instead of a file (smoke-run only; "
        "produces no evidence about forecast quality)",
    )
    parser.add_argument(
        "--model", choices=["seasonal_naive", "moving_average", "holtwinters", "all"], default="all"
    )
    parser.add_argument("--season", type=int, default=60)
    parser.add_argument("--window", type=int, default=None)
    parser.add_argument("--alpha", type=float, default=0.3)
    parser.add_argument("--beta", type=float, default=0.1)
    parser.add_argument("--gamma", type=float, default=0.1)
    parser.add_argument("--multiplicative", action="store_true")
    parser.add_argument("--train-fraction", type=float, default=0.7)
    parser.add_argument("--horizon", type=int, default=12)
    parser.add_argument("--interval", type=float, default=0.8)
    parser.add_argument("--step", type=int, default=None)
    args = parser.parse_args(argv)

    try:
        if args.synthetic is not None:
            series = synthetic_series(length=args.synthetic, season_length=args.season)
            print(
                f"SYNTHETIC SERIES ({len(series)} points, seed 42): pipeline smoke-run only, "
                "not evidence about forecast quality.\n"
            )
        else:
            series = _read_series(args.input)
        names = ["seasonal_naive", "moving_average", "holtwinters"] if args.model == "all" else [args.model]
        factories = {name: _build_factory(name, args) for name in names}
        results = compare(series, factories, args.train_fraction, args.horizon, step=args.step)
    except (ValueError, ModelError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(format_table(results))
    print(
        "\nBacktest diagnostics on the supplied series only -- not a measured claim about forecast "
        "quality on a real workload trace (docs/evaluation.md, Construct threats)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
