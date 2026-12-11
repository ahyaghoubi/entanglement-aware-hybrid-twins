"""Start or resume a campaign unattended, after boot or after a failure.

The measurement machine has no UPS and its power cuts are scheduled
(bring-up-log.md, 26/09/2026). ``thesis-campaign.service`` runs this at boot
and again after any failure. It:

1. exits at once if the campaign already finished (``_campaign/COMPLETE``,
   and with ``ADAPTIVE=1`` also ``_campaign/ADAPTIVE_COMPLETE``);
2. waits until the cluster is genuinely ready: every node Ready, every pod
   in the platform namespaces Running and ready (or Succeeded), every
   Knative Service, Trigger and the Broker Ready, and Prometheus answering;
3. resolves the NodePort load endpoints from the nodes that actually host
   RabbitMQ and the broker ingress. Container IPs can change when Docker
   restarts the k3d nodes, so they are never taken from a config file;
4. runs a short, unmeasured warm-up load inside the generator slice, so
   the first measured run after a cold boot does not also carry the cold
   start of every twin;
5. records the environment (``campaign.environment``), when it changed,
   and hands over to ``harness run``, whose resume skips every complete run
   record. The harness itself waits out announced power cuts
   (harness/outages.py).
6. with ``ADAPTIVE=1``, once the base plan is complete, runs adaptive
   repetition rounds until every confirmatory cell is settled
   (``campaign.adaptive``, ADR-0027).

Each stage is written to ``<out>/_campaign/status.json`` for the notifier. A
gate that times out exits non-zero, and systemd retries later. Standard
library only (ADR-0013).
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from campaign import adaptive, environment
from harness.run import write_campaign_status
from harness import live

__all__ = ["CampaignConfig", "load_config", "cluster_ready", "resolve_endpoints", "main"]

PLATFORM_NAMESPACES = (
    "ktwin", "ktwin-system", "knative-serving", "knative-eventing", "kourier-system", "keda",
    "rabbitmq-system", "cert-manager", "scylla-operator", "monitoring", "kube-system",
)
MQTT_NODEPORT = 31883
INGRESS_NODEPORT = 31080


@dataclass(frozen=True)
class CampaignConfig:
    matrix: str
    systems: str
    scenarios: str
    scenarios_dir: str
    collection_config: str
    seed: int
    out: Path
    kubeconfig: str
    context: str
    outage_schedule: str | None = None
    drain_timeout: float = 600.0
    ready_timeout: float = 1800.0
    warmup_seconds: int = 120
    python: str = sys.executable
    adaptive: bool = False
    preregistration: str = "experiments/matrix/pre-registration.json"
    # Campaign 2 (ADR-0030): steady publishing before each measured window
    # so the collector's ODTE window is full; None leaves the harness default.
    lead_in_seconds: float | None = None
    # Deviation 4 (25/10/2026): extend the lead-in until desired replicas
    # have held this long, up to LEAD_IN_MAX_SECONDS; None leaves it fixed.
    lead_in_settle_seconds: float | None = None
    lead_in_max_seconds: float | None = None


_KEYS = {
    "MATRIX", "SYSTEMS", "SCENARIOS", "SCENARIOS_DIR", "COLLECTION_CONFIG", "SEED", "OUT", "KUBECONFIG",
    "CONTEXT", "OUTAGE_SCHEDULE", "DRAIN_TIMEOUT", "READY_TIMEOUT", "WARMUP_SECONDS", "PYTHON",
    "ADAPTIVE", "PREREGISTRATION", "LEAD_IN_SECONDS", "LEAD_IN_SETTLE_SECONDS", "LEAD_IN_MAX_SECONDS",
}


def load_config(path: Path) -> CampaignConfig:
    """``KEY=value`` lines; unknown keys are rejected, so a typo fails loudly."""
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep:
            raise ValueError(f"{path}: not KEY=value: {line!r}")
        values[key.strip()] = value.strip()
    unknown = sorted(set(values) - _KEYS)
    if unknown:
        raise ValueError(f"{path}: unknown key(s) {unknown}")
    required = ("MATRIX", "SYSTEMS", "SCENARIOS", "SCENARIOS_DIR", "COLLECTION_CONFIG", "SEED", "OUT",
                "KUBECONFIG", "CONTEXT")
    missing = [k for k in required if not values.get(k)]
    if missing:
        raise ValueError(f"{path}: missing {missing}")
    return CampaignConfig(
        matrix=values["MATRIX"], systems=values["SYSTEMS"], scenarios=values["SCENARIOS"],
        scenarios_dir=values["SCENARIOS_DIR"], collection_config=values["COLLECTION_CONFIG"],
        seed=int(values["SEED"]), out=Path(values["OUT"]), kubeconfig=values["KUBECONFIG"],
        context=values["CONTEXT"], outage_schedule=values.get("OUTAGE_SCHEDULE") or None,
        drain_timeout=float(values.get("DRAIN_TIMEOUT", "600")),
        ready_timeout=float(values.get("READY_TIMEOUT", "1800")),
        warmup_seconds=int(values.get("WARMUP_SECONDS", "120")),
        python=values.get("PYTHON", sys.executable),
        adaptive=values.get("ADAPTIVE", "0") == "1",
        preregistration=values.get("PREREGISTRATION", "experiments/matrix/pre-registration.json"),
        lead_in_seconds=float(values["LEAD_IN_SECONDS"]) if values.get("LEAD_IN_SECONDS") else None,
        lead_in_settle_seconds=(
            float(values["LEAD_IN_SETTLE_SECONDS"]) if values.get("LEAD_IN_SETTLE_SECONDS") else None
        ),
        lead_in_max_seconds=float(values["LEAD_IN_MAX_SECONDS"]) if values.get("LEAD_IN_MAX_SECONDS") else None,
    )


Kubectl = Callable[[Sequence[str]], str]


def _kubectl_for(config: CampaignConfig) -> Kubectl:
    def run(args: Sequence[str]) -> str:
        result = subprocess.run(
            ["kubectl", "--kubeconfig", config.kubeconfig, "--context", config.context, *args],
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            raise RuntimeError(f"kubectl {' '.join(args[:3])}: {result.stderr.strip()[-300:]}")
        return result.stdout
    return run


def _ready_condition(item: dict, kind: str = "Ready") -> bool:
    return any(c.get("type") == kind and c.get("status") == "True"
               for c in (item.get("status") or {}).get("conditions") or [])


def cluster_ready(kubectl: Kubectl) -> list[str]:
    """Everything that is not ready yet, as readable reasons; empty means
    ready. A pod being deleted (Knative scale-to-zero) does not count."""
    problems: list[str] = []
    for node in json.loads(kubectl(["get", "nodes", "-o", "json"]))["items"]:
        if not _ready_condition(node):
            problems.append(f"node {node['metadata']['name']} not Ready")
    pods = json.loads(kubectl(["get", "pods", "-A", "-o", "json"]))["items"]
    for pod in pods:
        meta = pod["metadata"]
        if meta.get("namespace") not in PLATFORM_NAMESPACES or meta.get("deletionTimestamp"):
            continue
        phase = (pod.get("status") or {}).get("phase")
        if phase == "Succeeded":
            continue
        if phase != "Running" or not _ready_condition(pod):
            problems.append(f"pod {meta['namespace']}/{meta['name']} {phase}, not ready")
    for kind in ("ksvc", "triggers", "brokers"):
        for item in json.loads(kubectl(["get", kind, "-n", "ktwin", "-o", "json"]))["items"]:
            if not _ready_condition(item):
                problems.append(f"{kind} {item['metadata']['name']} not Ready")
    return problems


def resolve_endpoints(kubectl: Kubectl) -> tuple[str, str]:
    """``(target_url, mqtt_target)`` on the nodes hosting RabbitMQ and the
    broker ingress, which saves kube-proxy a node-to-node hop."""
    rabbit = json.loads(kubectl(["get", "pod", "-n", "ktwin", "rabbitmq-server-0", "-o", "json"]))
    ingress_pods = json.loads(kubectl([
        "get", "pods", "-n", "ktwin", "-l",
        "eventing.knative.dev/broker=ktwin,eventing.knative.dev/brokerRole=ingress", "-o", "json",
    ]))["items"]
    running = [p for p in ingress_pods if (p.get("status") or {}).get("phase") == "Running"]
    if not running:
        raise RuntimeError("no running broker ingress pod")
    mqtt_ip = (rabbit.get("status") or {}).get("hostIP")
    ingress_ip = (running[0].get("status") or {}).get("hostIP")
    if not mqtt_ip or not ingress_ip:
        raise RuntimeError("load-endpoint pods have no hostIP yet")
    return f"http://{ingress_ip}:{INGRESS_NODEPORT}/", f"{mqtt_ip}:{MQTT_NODEPORT}"


def _reachable(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=3):
            return True
    except OSError:
        return False


def _prometheus_ready(config: CampaignConfig) -> bool:
    base = json.loads(Path(config.collection_config).read_text()).get("prometheus_base_url", "http://localhost:9090")
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/-/ready", timeout=5) as response:
            return response.status == 200
    except OSError:
        return False


def wait_until_ready(config: CampaignConfig, kubectl: Kubectl, *, sleep=time.sleep, clock=time.monotonic) -> tuple[str, str]:
    deadline = clock() + config.ready_timeout
    last: list[str] = []
    while True:
        try:
            problems = cluster_ready(kubectl)
            if not _prometheus_ready(config):
                problems.append("Prometheus not answering on the collection config's address")
            if not problems:
                target_url, mqtt_target = resolve_endpoints(kubectl)
                host, _, port = mqtt_target.rpartition(":")
                ingress_host = target_url.split("//", 1)[1].split(":", 1)[0]
                if _reachable(host, int(port)) and _reachable(ingress_host, INGRESS_NODEPORT):
                    return target_url, mqtt_target
                problems = [f"load endpoints {mqtt_target} / {target_url} not reachable"]
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            problems = [str(exc)]
        if problems != last:
            print(f"waiting for readiness: {problems[:5]}", file=sys.stderr, flush=True)
            last = problems
        if clock() >= deadline:
            raise TimeoutError(f"cluster not ready after {config.ready_timeout:.0f}s: {problems[:5]}")
        sleep(15)


def warm_up(config: CampaignConfig, target_url: str, mqtt_target: str) -> None:
    """Unmeasured, low-rate load on both paths, inside the generator slice.
    Nothing it produces is recorded; the next run's pre-run queue gate
    (ADR-0023) drains whatever it leaves behind."""
    if config.warmup_seconds <= 0:
        return
    host, _, port = mqtt_target.rpartition(":")
    commands = [
        live.generator_argv([
            "python3", "experiments/configs/mqtt-replay/smart_city.py", "smart-city-1n-steady-ramp",
            "--seconds-limit", str(config.warmup_seconds), "--host", host, "--port", port,
        ]),
        live.generator_argv([
            "k6", "run", "--quiet", "experiments/configs/k6/ramp.js",
            "--env", f"TARGET_URL={target_url}", "--env", f"DURATION_SECONDS={config.warmup_seconds}",
            "--env", "START_RATE_HZ=5", "--env", "END_RATE_HZ=5",
        ]),
    ]
    processes = [subprocess.Popen(c, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True) for c in commands]
    for process in processes:
        _, err = process.communicate(timeout=config.warmup_seconds + 120)
        if process.returncode != 0:
            # A failed warm-up is reported but does not block: the harness's
            # own endpoint checks and monitors decide whether a run is valid.
            print(f"warm-up command exited {process.returncode}: {err.strip()[-300:]}", file=sys.stderr, flush=True)


def harness_argv(config: CampaignConfig, target_url: str, mqtt_target: str) -> list[str]:
    argv = [
        config.python, "-m", "harness", "run",
        "--matrix", config.matrix, "--systems", config.systems, "--scenarios", config.scenarios,
        "--scenarios-dir", config.scenarios_dir, "--collection-config", config.collection_config,
        "--seed", str(config.seed), "--out", str(config.out),
        "--kubeconfig", config.kubeconfig, "--context", config.context,
        "--target-url", target_url, "--mqtt-target", mqtt_target,
        "--drain-timeout", str(config.drain_timeout),
    ]
    if config.outage_schedule:
        argv += ["--outage-schedule", config.outage_schedule]
    if config.lead_in_seconds is not None:
        argv += ["--lead-in-seconds", f"{config.lead_in_seconds:g}"]
    if config.lead_in_settle_seconds is not None:
        argv += ["--lead-in-settle-seconds", f"{config.lead_in_settle_seconds:g}"]
    if config.lead_in_max_seconds is not None:
        argv += ["--lead-in-max-seconds", f"{config.lead_in_max_seconds:g}"]
    return argv


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="campaign.resume", description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=Path("/etc/thesis-campaign.conf"))
    args = parser.parse_args(argv)
    config = load_config(args.config)
    complete = config.out / "_campaign" / "COMPLETE"
    adaptive_complete = config.out / "_campaign" / "ADAPTIVE_COMPLETE"
    if complete.exists() and (not config.adaptive or adaptive_complete.exists()):
        print(f"campaign already complete ({complete}); nothing to do", file=sys.stderr)
        return 0
    write_campaign_status(config.out, "waiting_for_cluster")
    kubectl = _kubectl_for(config)
    try:
        target_url, mqtt_target = wait_until_ready(config, kubectl)
    except TimeoutError as exc:
        write_campaign_status(config.out, "cluster_not_ready", detail=str(exc)[:300])
        print(str(exc), file=sys.stderr)
        return 1
    print(f"cluster ready; load endpoints {target_url} and {mqtt_target}", file=sys.stderr, flush=True)
    write_campaign_status(config.out, "warming_up", target_url=target_url, mqtt_target=mqtt_target)
    warm_up(config, target_url, mqtt_target)
    try:
        # Provenance, not a gate: a probe that fails is recorded as such, and
        # a crash here must never stop the campaign.
        written = environment.write_if_changed(config.out, environment.collect(
            kubectl=["kubectl", "--kubeconfig", config.kubeconfig, "--context", config.context],
        ))
        if written:
            print(f"environment manifest written: {written}", file=sys.stderr, flush=True)
    except Exception as exc:  # noqa: BLE001 -- see above
        print(f"environment manifest not written: {exc}", file=sys.stderr, flush=True)
    def run_harness(extra: Sequence[str] = ()) -> int:
        argv = [*harness_argv(config, target_url, mqtt_target), *extra]
        return subprocess.run(argv, env=dict(os.environ)).returncode

    if not complete.exists():
        write_campaign_status(config.out, "starting_harness")
        code = run_harness()
        if code != 0:
            write_campaign_status(config.out, "harness_failed", exit_code=code)
            return code
        complete.parent.mkdir(parents=True, exist_ok=True)
        complete.write_text(time.strftime("%d/%m/%Y %H:%M:%S %Z\n"))
        write_campaign_status(config.out, "finished")
    if not config.adaptive:
        return 0
    return adaptive.run_rounds(
        config.out, seed=config.seed, matrix=config.matrix, preregistration=config.preregistration,
        run_harness=run_harness,
    )


if __name__ == "__main__":
    raise SystemExit(main())
