#!/usr/bin/env python3
"""Local HTTP rehearsal of the optional manufacturing DT->PT collector path.

Uses synthetic actions and heartbeats, not a physical machine or PLC. Evidence
stays in .local/pilots and is never a thesis campaign result.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / ".local/pilots" / time.strftime("manufacturing-dtpt-%Y%m%d-%H%M%S")
INTERFACE = "machine-twin-command"
INSTANCE = "machine-twin-command-001"


def request(url: str, data: dict | None = None) -> tuple[int, bytes]:
    payload = json.dumps(data).encode() if data is not None else None
    headers = {"Content-Type": "application/cloudevents+json"} if data and "specversion" in data else {"Content-Type": "application/json"}
    with urllib.request.urlopen(urllib.request.Request(url, data=payload, headers=headers), timeout=5) as response:
        return response.status, response.read()


def timestamp(when: datetime) -> str:
    return when.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def event(phase: str, action_id: str, when: datetime) -> dict:
    return {
        "specversion": "1.0", "id": f"{phase}-{action_id}",
        "source": INSTANCE, "type": f"ktwin.virtual.{INTERFACE}",
        "time": timestamp(when), "datacontenttype": "application/json",
        "actionphase": phase, "actionid": action_id,
        "data": {"command": "noop"},
    }


def main() -> int:
    OUT.mkdir(parents=True)
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    config = {
        "window_seconds": 10, "listen_host": "127.0.0.1", "listen_port": port,
        "histogram_buckets": [0.1, 0.2, 0.5, 1.0, 2.0],
        "interfaces": {INTERFACE: {
            "desired_timeliness_td": 1.0,
            "nominal_update_period": 2.0,
            "enable_dt_to_pt": True,
            "action_desired_timeliness_td": 1.0,
            "expected_heartbeats_per_second": 0.2,
        }},
        "instance_interface_map": {INSTANCE: INTERFACE},
    }
    (OUT / "collector-config.json").write_text(json.dumps(config, indent=2) + "\n")
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    logfile = (OUT / "collector.log").open("w")
    process = subprocess.Popen(
        [sys.executable, "-m", "odte_collector", "--config", str(OUT / "collector-config.json")],
        cwd=ROOT, env=env, stdout=logfile, stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(50):
            try:
                if request(base + "/healthz")[0] == 200:
                    break
            except Exception:
                time.sleep(0.1)
        else:
            raise RuntimeError("local collector did not become healthy")
        now = datetime.now(timezone.utc)
        statuses: list[int] = []
        for index in range(4):
            statuses.append(request(base + "/events", event("requested", str(index), now - timedelta(milliseconds=200)))[0])
        for index in range(3):
            statuses.append(request(base + "/events", event("completed", str(index), now))[0])
        statuses.append(request(base + "/heartbeat", {
            "twin_interface": INTERFACE, "twin_instance": INSTANCE,
        })[0])
        _, body = request(base + "/odte")
        snapshot = json.loads(body)
        result = snapshot["instances"][INSTANCE]["dt_to_pt"]
        passed = (
            all(status == 204 for status in statuses)
            and result["timeliness"] == 1.0
            and result["reliability"] == 0.75
            and result["availability"] == 0.5
            and result["odte"] == 0.375
        )
        summary = {
            "purpose": "synthetic local HTTP DT->PT component rehearsal; not machine actuation or campaign data",
            "statuses": statuses, "dt_to_pt": result, "pass": passed,
        }
        (OUT / "snapshot.json").write_text(json.dumps(snapshot, indent=2) + "\n")
        (OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        print(f"Evidence: {OUT}")
        print(json.dumps(summary, indent=2))
        return 0 if passed else 1
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        logfile.close()


if __name__ == "__main__":
    raise SystemExit(main())
