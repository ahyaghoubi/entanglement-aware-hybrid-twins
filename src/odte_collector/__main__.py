"""CLI entry point: ``python3 -m odte_collector --config path.json [--port 8080]``."""

from __future__ import annotations

import argparse
import dataclasses
import sys
from typing import Sequence

from ktwin_common.httpsrv import serve
from ktwin_common.logs import get_logger
from ktwin_common.timeutil import SystemClock

from .config import ConfigError, load_from_json
from .server import Collector, build_routes

__all__ = ["main"]

_log = get_logger("odte_collector")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="odte_collector",
        description="ODTE Collector: a Knative Trigger sink exporting the ODTE metric "
        "(ADR-0005) as Prometheus series.",
    )
    parser.add_argument("--config", required=True, help="path to a JSON collector configuration file")
    parser.add_argument("--port", type=int, default=None, help="override the configured listen_port")
    parser.add_argument("--host", default=None, help="override the configured listen_host")
    args = parser.parse_args(argv)

    try:
        config = load_from_json(args.config)
    except (ConfigError, OSError, ValueError) as exc:
        _log.error("failed to load configuration", extra={"config": args.config, "error": str(exc)})
        return 2

    overrides = {}
    if args.port is not None:
        overrides["listen_port"] = args.port
    if args.host is not None:
        overrides["listen_host"] = args.host
    if overrides:
        config = dataclasses.replace(config, **overrides)

    collector = Collector(config, clock=SystemClock())
    server = serve(build_routes(collector), host=config.listen_host, port=config.listen_port)
    _log.info(
        "odte_collector starting",
        extra={"host": config.listen_host, "port": config.listen_port, "window_seconds": config.window_seconds},
    )
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
