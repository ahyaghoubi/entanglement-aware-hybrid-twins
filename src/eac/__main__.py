"""CLI entry point: ``python3 -m eac --config path.json [--once] [--dry-run] [--port 8081]``.

Config file shape (JSON, loaded by :meth:`eac.knowledge.Knowledge.from_config`
plus the top-level keys read here for the I/O adapters):

    {
      "interfaces": {"<name>": {odte_target, desired_timeliness_td,
                                 min_replicas, max_replicas,
                                 latency_critical, allowed_modes,
                                 queue_name, queue_vhost, ...}},
      "graph": {"<name>": ["<instance_id>", ...]},
      "policy": {...PolicyConfig overrides...},
      "prometheus": {"base_url": "http://prometheus:9090"},
      "rabbitmq": {"base_url": "http://rabbitmq:15672",
                   "username_env": "RABBITMQ_MANAGEMENT_USERNAME",
                   "password_env": "RABBITMQ_MANAGEMENT_PASSWORD"},
      "forecaster": {"base_url": "http://forecaster:8080"},
      "kubernetes": {"base_url": null, "namespace": "default", "api": {...K8sApiConfig overrides...}},
      "period_seconds": 30.0,
      "jitter_seconds": 5.0
    }

``rabbitmq``, ``forecaster`` and ``kubernetes`` are optional; omitting
``kubernetes`` is fine when running with ``--dry-run``, which is also the
only mode exercised by anything in this repository (no real cluster).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from ktwin_common.httpclient import HttpClient
from ktwin_common.httpsrv import metrics_route, serve
from ktwin_common.logs import get_logger
from ktwin_common.timeutil import SystemClock

from . import execute, loop, monitor
from .knowledge import Knowledge

_log = get_logger(__name__)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="eac", description="Entanglement-Aware Controller")
    parser.add_argument("--config", required=True, help="path to the JSON config file")
    parser.add_argument("--once", action="store_true", help="run a single reconcile and exit")
    parser.add_argument(
        "--dry-run", action="store_true", help="use DryRunExecutor instead of the Kubernetes API"
    )
    parser.add_argument("--port", type=int, default=8081, help="port for the /metrics endpoint")
    return parser


def _load_config(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _rabbitmq_client(cfg: dict[str, Any]) -> HttpClient:
    """Build the RabbitMQ management-API client.

    The management API authenticates with **HTTP Basic**, not a bearer token
    (bearer only works if the broker has OAuth2 configured separately), so
    credentials are supplied as a username/password pair. They are read from
    environment variables named by ``username_env`` / ``password_env`` so the
    values live in a Kubernetes Secret and never in the ConfigMap; literal
    ``username``/``password`` keys are accepted for local runs. A bearer
    ``token`` is still accepted for a broker that really does use OAuth2.
    """
    base_url = cfg["base_url"]
    token = cfg.get("token")
    if token:
        return HttpClient(base_url, token=token)

    username = cfg.get("username") or os.environ.get(cfg.get("username_env", ""), "")
    password = cfg.get("password") or os.environ.get(cfg.get("password_env", ""), "")
    if username and password:
        return HttpClient(base_url, basic_auth=(username, password))
    if username or password:
        raise ValueError(
            "config.rabbitmq needs both a username and a password (or neither); "
            "check the *_env variables are set from the Secret"
        )
    _log.warning(
        "rabbitmq_unauthenticated",
        extra={
            "detail": "no RabbitMQ management credentials configured; requests will be "
            "unauthenticated and the management API will reject them unless it allows "
            "anonymous access",
            "base_url": base_url,
        },
    )
    return HttpClient(base_url)


def _build_runtime(config: dict[str, Any], *, dry_run: bool) -> loop.EacRuntime:
    knowledge = Knowledge.from_config(config)

    prom_cfg = config.get("prometheus")
    if not prom_cfg or "base_url" not in prom_cfg:
        raise ValueError("config.prometheus.base_url is required")
    # The kube-state-metrics exhaustion queries (ADR-0039) are scoped to the
    # twins' namespace: the one the executor patches, unless stated here.
    prometheus = monitor.PrometheusClient(
        HttpClient(prom_cfg["base_url"], token=prom_cfg.get("token")),
        namespace=prom_cfg.get("namespace") or (config.get("kubernetes") or {}).get("namespace"),
    )

    rabbit_cfg = config.get("rabbitmq")
    rabbitmq = (
        monitor.RabbitMqClient(_rabbitmq_client(rabbit_cfg)) if rabbit_cfg else None
    )

    # The rule arm (forecast_enabled false) gets no forecaster client at all:
    # with one configured but not deployed, every tick queried a Service that
    # does not exist and logged retries (campaign 2 smoke test, 05/10/2026).
    forecaster_cfg = config.get("forecaster")
    forecaster = (
        monitor.ForecasterClient(HttpClient(forecaster_cfg["base_url"], token=forecaster_cfg.get("token")))
        if forecaster_cfg and knowledge.config.forecast_enabled
        else None
    )

    if dry_run:
        executor: execute.Executor = execute.DryRunExecutor()
    else:
        k8s_cfg = config.get("kubernetes", {})
        http = execute.in_cluster_http_client(k8s_cfg.get("base_url"))
        api = execute.K8sApiConfig(namespace=k8s_cfg.get("namespace", "default"), **k8s_cfg.get("api", {}))
        executor = execute.KubernetesExecutor(http, api)

    return loop.EacRuntime(
        prometheus=prometheus,
        knowledge=knowledge,
        executor=executor,
        clock=SystemClock(),
        rabbitmq=rabbitmq,
        forecaster=forecaster,
    )


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    config = _load_config(args.config)
    runtime = _build_runtime(config, dry_run=args.dry_run)
    controller = loop.Controller(runtime)

    if args.once:
        actions = controller.reconcile_once()
        _log.info("once_complete", extra={"actions": len(actions)})
        return 0

    server = serve([metrics_route(controller.registry.render, controller.registry.CONTENT_TYPE)], port=args.port)
    server.start()
    try:
        controller.run_forever(
            period_seconds=float(config.get("period_seconds", 30.0)),
            jitter_seconds=float(config.get("jitter_seconds", 5.0)),
        )
    finally:
        server.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
