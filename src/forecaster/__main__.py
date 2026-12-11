"""CLI entry point: ``python3 -m forecaster --model holtwinters --season 60
--port 8082 [--config path.json]``.

See ``forecaster.backtest`` for the offline walk-forward backtest CLI
(``python3 -m forecaster.backtest``), which is a separate entry point since
it does not start a server.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from ktwin_common.httpsrv import serve
from ktwin_common.logs import get_logger
from ktwin_common.timeutil import SystemClock

from .burst_guard import BurstGuard
from .models import HoltWinters, MovingAverage, SeasonalNaive
from .server import ForecasterEngine, ForecasterServerConfig, build_routes

__all__ = ["main"]

_log = get_logger("forecaster")


def _build_config(args: argparse.Namespace, overrides: dict[str, Any]) -> ForecasterServerConfig:
    season = int(overrides.get("season", args.season))
    window = int(overrides.get("window", args.window) or season)
    alpha = float(overrides.get("alpha", args.alpha))
    beta = float(overrides.get("beta", args.beta))
    gamma = float(overrides.get("gamma", args.gamma))
    additive = bool(overrides.get("additive", not args.multiplicative))
    interval = float(overrides.get("interval", args.interval))
    model_name = str(overrides.get("model", args.model))

    if model_name == "seasonal_naive":
        factory = lambda: SeasonalNaive(season_length=season, interval=interval)  # noqa: E731
    elif model_name == "moving_average":
        factory = lambda: MovingAverage(window=window, interval=interval)  # noqa: E731
    elif model_name == "holtwinters":
        factory = lambda: HoltWinters(  # noqa: E731
            alpha=alpha, beta=beta, gamma=gamma, season_length=season, additive=additive, interval=interval
        )
    else:
        raise ValueError(f"unknown model {model_name!r}")

    guard = BurstGuard(
        trip_threshold=float(overrides.get("trip_threshold", args.trip_threshold)),
        trip_dwell=int(overrides.get("trip_dwell", args.trip_dwell)),
        release_dwell=int(overrides.get("release_dwell", args.release_dwell)),
    )

    return ForecasterServerConfig(
        model_factory=factory,
        model_name=model_name,
        step_seconds=float(overrides.get("step_seconds", args.step_seconds)),
        horizon_steps=int(overrides.get("horizon_steps", args.horizon_steps)),
        min_observations=int(overrides.get("min_observations", args.min_observations)),
        refit_every=int(overrides.get("refit_every", args.refit_every)),
        burst_guard=guard,
        listen_host=str(overrides.get("host", args.host)),
        listen_port=int(overrides.get("port", args.port)),
        interface=overrides.get("interface", args.interface),
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m forecaster",
        description="The forecaster's HTTP server: a KEDA metrics-api-compatible arrival-rate "
        "predictor with a burst guard (docs/design.md#d2).",
    )
    parser.add_argument("--model", choices=["seasonal_naive", "moving_average", "holtwinters"], default="holtwinters")
    parser.add_argument("--season", type=int, default=60)
    parser.add_argument("--window", type=int, default=None)
    parser.add_argument("--alpha", type=float, default=0.3)
    parser.add_argument("--beta", type=float, default=0.1)
    parser.add_argument("--gamma", type=float, default=0.1)
    parser.add_argument("--multiplicative", action="store_true")
    parser.add_argument("--interval", type=float, default=0.8, help="nominal prediction-interval level")
    parser.add_argument("--step-seconds", type=float, default=60.0, help="seconds between observations")
    parser.add_argument("--horizon-steps", type=int, default=5, help="steps ahead /forecast reports")
    parser.add_argument("--min-observations", type=int, default=4, help="observations required before first refit")
    parser.add_argument("--refit-every", type=int, default=1, help="observations between refits")
    parser.add_argument("--trip-threshold", type=float, default=0.0, help="burst guard: tolerance beyond the band")
    parser.add_argument("--trip-dwell", type=int, default=3, help="burst guard: consecutive breaches to trip")
    parser.add_argument("--release-dwell", type=int, default=3, help="burst guard: consecutive in-band to release")
    parser.add_argument("--interface", default=None,
                        help="the one Twin Interface this instance forecasts (others get no forecast)")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8082)
    parser.add_argument("--config", type=Path, default=None, help="optional JSON file overriding any of the above")
    args = parser.parse_args(argv)

    overrides: dict[str, Any] = {}
    if args.config is not None:
        overrides = json.loads(args.config.read_text(encoding="utf-8"))

    try:
        config = _build_config(args, overrides)
    except ValueError as exc:
        _log.error("invalid forecaster configuration", extra={"error": str(exc)})
        return 2

    engine = ForecasterEngine(config, clock=SystemClock())
    server = serve(build_routes(engine), host=config.listen_host, port=config.listen_port)
    _log.info(
        "forecaster starting",
        extra={
            "host": config.listen_host,
            "port": config.listen_port,
            "model": config.model_name,
            "horizon_seconds": config.horizon_seconds,
        },
    )
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
