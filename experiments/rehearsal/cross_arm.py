#!/usr/bin/env python3
"""Short Mac-only pilot of every active system arm; never thesis measurements.

Requires the dedicated local k3d cluster to be in the generated
``ours-predictive`` state. Evidence is written under ``.local/pilots`` so the
campaign analysis cannot ingest it. The original arm is reapplied in finally.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import urllib.request

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "experiments")]
from harness.collect import parse_k6_summary  # noqa: E402
from harness.live import parse_emqtt_bench_output  # noqa: E402

OUT = ROOT / ".local/pilots" / time.strftime("cross-arm-%Y%m%d-%H%M%S")
KUBECONFIG = ROOT / ".local/kubeconfig-ktwin-thesis.yaml"
CONTEXT = "k3d-ktwin-thesis"
K = ["kubectl", "--kubeconfig", str(KUBECONFIG), "--context", CONTEXT, "-n", "ktwin"]
D = ["docker", "--context", "desktop-linux"]
MQTT = "emqx/emqtt-bench@sha256:d13ba5d7fb3c75e33df91ae571fd1dea2acad53a7a638dc63dde997621818c3b"
K6 = "grafana/k6@sha256:4f82892217f3110cb233e2b2622bcc97fabc70f14bd241fbfbfe7305105c68aa"
ARMS = [
    "ktwin-vanilla", "all-microservice", "over-provisioned",
    "under-provisioned", "keda-reactive-strongest", "ours-rule",
    "ours-predictive",
]
IFACE = "ngsi-ld-city-parkingspot"
INSTANCE = "ngsi-ld-city-parkingspot-001"
PORT_FORWARDS: list[subprocess.Popen] = []


def command(argv: list[str], *, timeout: float = 180, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=ROOT, env=env, text=True, capture_output=True, timeout=timeout)


def checked(argv: list[str], *, timeout: float = 180, env: dict[str, str] | None = None) -> str:
    result = command(argv, timeout=timeout, env=env)
    if result.returncode:
        raise RuntimeError(f"{argv[0]} failed ({result.returncode}): {result.stderr[-700:]}")
    return result.stdout


def get(kind: str, name: str) -> dict:
    return json.loads(checked(K + ["get", kind, name, "-o", "json"]))


def current_specs() -> dict[str, dict]:
    items = json.loads(checked(K + ["get", "twininterfaces", "-o", "json"]))["items"]
    return {item["metadata"]["name"]: item["spec"] for item in items}


def forward(service: str, local: int, remote: int) -> None:
    logfile = (OUT / f"port-forward-{service}.log").open("w")
    proc = subprocess.Popen(
        K + ["port-forward", f"svc/{service}", f"{local}:{remote}"],
        cwd=ROOT, stdout=logfile, stderr=subprocess.STDOUT, start_new_session=True,
    )
    PORT_FORWARDS.append(proc)
    for _ in range(40):
        if proc.poll() is not None:
            raise RuntimeError(f"port-forward {service} exited; see {logfile.name}")
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{local}/", timeout=0.3).close()
            return
        except Exception:
            time.sleep(0.25)
    # MQTT is not HTTP; a live process after the grace period is enough here.
    if proc.poll() is not None:
        raise RuntimeError(f"port-forward {service} exited; see {logfile.name}")


def apply(arm: str) -> None:
    env = dict(os.environ, KUBECONFIG=str(KUBECONFIG))
    checked(["bash", "src/manifests/overlays/apply.sh", arm], timeout=600, env=env)


def expected_spec(arm: str) -> dict[str, dict]:
    path = ROOT / "src/manifests/overlays" / arm / "twin-interfaces.yaml"
    return {obj["metadata"]["name"]: obj["spec"] for obj in yaml.safe_load_all(path.read_text())}


def wait_for_modes(arm: str, *, timeout: float = 150) -> dict:
    expected = expected_spec(arm)
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        items = json.loads(checked(K + ["get", "twininterfaces", "-o", "json"]))["items"]
        by_name = {item["metadata"]["name"]: item for item in items}
        last = {
            name: {
                "mode": by_name.get(name, {}).get("spec", {}).get("executionMode"),
                "observed_mode": by_name.get(name, {}).get("status", {}).get("observedExecutionMode"),
                "policy": by_name.get(name, {}).get("spec", {}).get("scalingPolicy"),
                "min_scale": by_name.get(name, {}).get("spec", {}).get("service", {}).get("autoScaling", {}).get("minScale"),
                "max_scale": by_name.get(name, {}).get("spec", {}).get("service", {}).get("autoScaling", {}).get("maxScale"),
            }
            for name in expected
        }
        if all(
            last[name]["mode"] == spec["executionMode"]
            and last[name]["observed_mode"] == spec["executionMode"]
            and last[name]["policy"] == spec["scalingPolicy"]
            and last[name]["min_scale"] == spec["service"]["autoScaling"]["minScale"]
            and last[name]["max_scale"] == spec["service"]["autoScaling"]["maxScale"]
            for name, spec in expected.items()
        ):
            return {"ready": True, "interfaces": last}
        time.sleep(3)
    return {"ready": False, "interfaces": last}


def http_probe(arm: str) -> dict:
    args = D + [
        "run", "--rm", "-v", f"{ROOT}:/work:ro", K6, "run", "--quiet",
        "-e", "TARGET_URL=http://host.docker.internal:19081/",
        "-e", "START_RATE_HZ=1", "-e", "END_RATE_HZ=1",
        "-e", "DURATION_SECONDS=6", "/work/experiments/configs/k6/ramp.js",
    ]
    result = command(args, timeout=55)
    (OUT / f"{arm}-k6.log").write_text(result.stdout + "\n" + result.stderr)
    summary = json.loads(result.stdout[result.stdout.index("{"):]) if "{" in result.stdout else {}
    parsed = parse_k6_summary(summary) if summary else None
    failed = summary.get("metrics", {}).get("http_req_failed", {}).get("values", {}).get("rate")
    return {
        "exit_code": result.returncode,
        "iterations": parsed.iterations if parsed else None,
        "failed_rate": failed,
        "ok": result.returncode == 0 and parsed is not None and (parsed.iterations or 0) > 0 and failed == 0,
    }


def mqtt_probe(arm: str) -> dict:
    cfg = {
        "broker_host": "host.docker.internal", "broker_port": 19883,
        "qos": 1, "payload_bytes": 256, "payload": {"status": "free"},
        "topic_template": f"ktwin/real/{IFACE}/{INSTANCE}",
        "profile": {"type": "ramp", "start_rate_hz": 1, "end_rate_hz": 1, "duration_seconds": 6},
    }
    config_path = OUT / f"{arm}-mqtt-config.json"
    config_path.write_text(json.dumps(cfg, indent=2) + "\n")
    bindir = OUT / "bin"
    bindir.mkdir(exist_ok=True)
    shim = bindir / "emqtt_bench"
    shim.write_text(f'#!/bin/sh\nexec docker --context desktop-linux run --rm {MQTT} "$@"\n')
    shim.chmod(0o755)
    env = dict(os.environ, PATH=str(bindir) + os.pathsep + os.environ["PATH"])
    result = command(
        ["bash", "experiments/configs/emqtt-bench/invoke.sh", str(config_path), "--segment-seconds", "6"],
        timeout=55, env=env,
    )
    (OUT / f"{arm}-mqtt.log").write_text(result.stdout + "\n" + result.stderr)
    parsed = parse_emqtt_bench_output(result.stdout)
    return {
        "exit_code": result.returncode, "published": parsed.published, "failed": parsed.failed,
        "ok": result.returncode == 0 and parsed.published is not None and parsed.published > 0 and parsed.failed == 0,
    }


def main() -> int:
    OUT.mkdir(parents=True)
    print(f"Pilot evidence: {OUT}", flush=True)
    if checked(["kubectl", "--kubeconfig", str(KUBECONFIG), "config", "current-context"]).strip() != CONTEXT:
        raise RuntimeError("dedicated kubeconfig does not point at the thesis cluster")
    original_specs = current_specs()
    original_configs = {
        name: get("configmap", name)["data"]
        for name in ("eac-config", "odte-collector-config")
    }
    for name, file in (
        ("eac-config", "eac-config.json"),
        ("odte-collector-config", "collector-config.json"),
    ):
        actual = json.loads(original_configs[name]["config.json"])
        expected = json.loads((ROOT / "src/manifests/overlays/ours-predictive" / file).read_text())
        if actual != expected:
            raise RuntimeError(f"starting {name} differs from ours-predictive; refusing to overwrite it")
    (OUT / "initial-state.json").write_text(json.dumps({
        "purpose": "Mac-only functional pilot; no thesis measurements",
        "git_sha": checked(["git", "rev-parse", "HEAD"]).strip(),
        "specs": original_specs, "configs": original_configs,
    }, indent=2) + "\n")
    results: list[dict] = []
    try:
        forward("rabbitmq", 19883, 1883)
        forward("ktwin-broker-ingress", 19081, 80)
        for arm in ARMS:
            print(f"Applying {arm}", flush=True)
            row = {"arm": arm}
            try:
                apply(arm)
                row["modes"] = wait_for_modes(arm)
                row["eac_present"] = command(K + ["get", "deployment/eac"]).returncode == 0
                row["forecaster_present"] = command(K + ["get", "deployment/forecaster"]).returncode == 0
                row["http"] = http_probe(arm)
                row["mqtt"] = mqtt_probe(arm)
                row["ok"] = row["modes"]["ready"] and row["http"]["ok"] and row["mqtt"]["ok"]
            except Exception as exc:
                row["ok"] = False
                row["error"] = str(exc)
            results.append(row)
            (OUT / "results.json").write_text(json.dumps(results, indent=2) + "\n")
            print(f"{arm}: {'PASS' if row['ok'] else 'FAIL'}", flush=True)
    finally:
        try:
            apply("ours-predictive")
            restored = wait_for_modes("ours-predictive")
            final_specs = current_specs()
            final_configs = {name: get("configmap", name)["data"] for name in original_configs}
            restoration = {
                "modes_ready": restored["ready"],
                "specs_equal": final_specs == original_specs,
                "initial_mode_differences": [
                    name for name in original_specs
                    if original_specs[name].get("executionMode") != final_specs[name].get("executionMode")
                ],
                "configs_equal": final_configs == original_configs,
                "eac_present": command(K + ["get", "deployment/eac"]).returncode == 0,
                "forecaster_present": command(K + ["get", "deployment/forecaster"]).returncode == 0,
            }
            (OUT / "restoration.json").write_text(json.dumps(restoration, indent=2) + "\n")
            print(f"Restoration: {restoration}", flush=True)
        finally:
            for proc in PORT_FORWARDS:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGTERM)
            for proc in PORT_FORWARDS:
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
    # The predictive controller can legitimately change spec.executionMode
    # while the pilot is running. The declared overlay and reconciled status
    # are the restorable state; exact equality with a dynamic starting
    # snapshot is useful evidence but not a pass condition.
    restored_intent = all(restoration[key] for key in (
        "modes_ready", "configs_equal", "eac_present", "forecaster_present"
    ))
    return 0 if all(row["ok"] for row in results) and restored_intent else 1


if __name__ == "__main__":
    raise SystemExit(main())
