#!/usr/bin/env python3
"""Mac functional gate for MQTT -> service -> event-store delivery.

Use --preflight before load to require empty MQTT ingress and service queues
with live consumers. After a known publisher batch, pass its Unix start time;
the gate writes evidence outside campaign runs and exits nonzero unless all
measured downstream identities have fresh events and all four queues drain.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
K = ["kubectl", "--kubeconfig", str(ROOT / ".local/kubeconfig-ktwin-thesis.yaml"),
     "--context", "k3d-ktwin-thesis", "-n", "ktwin"]
INTERFACES = {
    "ngsi-ld-city-streetlight": [f"ngsi-ld-city-streetlight-{i:03d}" for i in range(1, 11)],
    "ngsi-ld-city-device": ["ngsi-ld-city-device-001"],
    "ngsi-ld-city-offstreetparking": ["ngsi-ld-city-offstreetparking-001"],
}
MQTT_INGRESS_QUEUE = "mqtt-dispatcher-queue"
SERVICE_QUEUE_PREFIXES = tuple("ktwin." + name + "." for name in
                       ("ngsi-ld-city-parkingspot", "ngsi-ld-city-streetlight",
                        "ngsi-ld-city-offstreetparking"))


def event(base_url: str, interface: str, instance: str) -> dict:
    url = f"{base_url.rstrip('/')}/api/v1/twin-events/{interface}/{instance}/latest"
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            timestamp = response.headers.get("Ce-Timestamp")
            return {"status": response.status, "timestamp": timestamp,
                    "data": json.loads(response.read())}
    except urllib.error.HTTPError as exc:
        return {"status": exc.code, "error": exc.read().decode(errors="replace")}
    except (OSError, ValueError) as exc:
        return {"status": None, "error": str(exc)}


def queues() -> dict[str, dict[str, int]]:
    result = subprocess.run(K + ["exec", "rabbitmq-server-0", "-c", "rabbitmq", "--",
                                "rabbitmqctl", "list_queues", "name", "messages_ready",
                                "messages_unacknowledged", "consumers"],
                            text=True, capture_output=True, timeout=75)
    if result.returncode:
        raise RuntimeError(result.stderr[-800:])
    rows = {}
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) == 4 and (parts[0] == MQTT_INGRESS_QUEUE
                                or parts[0].startswith(SERVICE_QUEUE_PREFIXES)):
            rows[parts[0]] = dict(zip(("ready", "unacknowledged", "consumers"), map(int, parts[1:])))
    return rows


def is_fresh(row: dict, since: float) -> bool:
    timestamp = row.get("timestamp")
    if row.get("status") != 200 or not timestamp:
        return False
    try:
        observed = datetime.strptime(timestamp[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    return observed.timestamp() >= since - 1


def queues_drained(rows: dict[str, dict[str, int]]) -> bool:
    return (len(rows) == len(SERVICE_QUEUE_PREFIXES) + 1
            and MQTT_INGRESS_QUEUE in rows
            and all(row["ready"] == row["unacknowledged"] == 0 and row["consumers"] > 0
                    for row in rows.values()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", type=float, help="Unix start time of known publisher batch")
    parser.add_argument("--preflight", action="store_true", help="require empty queues with consumers before load")
    parser.add_argument("--event-store-url", default="http://127.0.0.1:18080")
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.preflight:
        rows = queues()
        ok = queues_drained(rows)
        print(f"broker queue preflight: {'PASS' if ok else 'FAIL'}; {rows}")
        return 0 if ok else 1
    if args.since is None or args.out is None:
        parser.error("--since and --out are required for the delivery gate")
    deadline = time.monotonic() + args.timeout
    result = {}
    while True:
        events = {name: event(args.event_store_url, interface, name)
                  for interface, names in INTERFACES.items() for name in names}
        try:
            queue_rows = queues()
            queue_error = None
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            queue_rows = {}
            queue_error = str(exc)
        events_ok = all(is_fresh(row, args.since) for row in events.values())
        queue_ok = queues_drained(queue_rows)
        result = {"since": args.since, "events": events, "queues": queue_rows,
                  "queue_error": queue_error, "events_ok": events_ok,
                  "queues_drained": queue_ok, "passed": events_ok and queue_ok}
        if result["passed"] or time.monotonic() >= deadline:
            break
        time.sleep(5)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print(f"service delivery: {'PASS' if result['passed'] else 'FAIL'}; evidence: {args.out}")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
