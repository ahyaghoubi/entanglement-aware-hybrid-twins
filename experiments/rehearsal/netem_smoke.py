#!/usr/bin/env python3
"""Isolated Docker netem smoke test, separate from the thesis cluster.

Applies the existing calibrate.sh command path to a temporary container's
eth0, measures one-way egress delay by pinging a peer, and tears everything
down. This does not calibrate the planned cloud/edge topology or 1% loss.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import time

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / ".local/pilots" / time.strftime("netem-smoke-%Y%m%d-%H%M%S")
DOCKER = ["docker", "--context", "desktop-linux"]


def run(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=180)
    if check and result.returncode:
        raise RuntimeError(f"{' '.join(args[:4])}: {result.stderr[-500:]}")
    return result


def avg_ms(output: str) -> float:
    match = re.search(r"(?:rtt|round-trip) min/avg/max/[^=]+ = [\d.]+/([\d.]+)/", output)
    if not match:
        raise ValueError(f"could not parse ping average: {output[-500:]}")
    return float(match.group(1))


def main() -> int:
    OUT.mkdir(parents=True)
    suffix = str(int(time.time()))
    network = f"ktwin-netem-smoke-{suffix}"
    source = f"ktwin-netem-source-{suffix}"
    peer = f"ktwin-netem-peer-{suffix}"
    profile = {
        "interface": "eth0", "delay_ms": 40, "jitter_ms": 0,
        "loss_pct": 0,
        "calibration": {"sample_count": 5, "tolerance_fraction": 0.15},
    }
    (OUT / "profile.json").write_text(json.dumps(profile, indent=2) + "\n")
    created = False
    try:
        run(DOCKER + ["network", "create", network])
        created = True
        run(DOCKER + ["run", "-d", "--rm", "--name", peer, "--network", network,
                      "--network-alias", "edge-link", "alpine:3.20", "sleep", "300"])
        run(DOCKER + ["run", "-d", "--rm", "--name", source, "--network", network,
                      "--cap-add", "NET_ADMIN", "alpine:3.20", "sleep", "300"])
        run(DOCKER + ["exec", source, "apk", "add", "-q", "--no-cache", "bash", "python3", "iproute2", "iputils"])
        run(DOCKER + ["cp", str(ROOT / "experiments/configs/netem/calibrate.sh"), f"{source}:/tmp/calibrate.sh"])
        run(DOCKER + ["cp", str(OUT / "profile.json"), f"{source}:/tmp/profile.json"])
        baseline = run(DOCKER + ["exec", source, "ping", "-c", "5", "-i", "0.2", "edge-link"])
        (OUT / "baseline-ping.log").write_text(baseline.stdout + baseline.stderr)
        applied = run(DOCKER + ["exec", source, "bash", "/tmp/calibrate.sh", "/tmp/profile.json", "--yes", "--no-measure"])
        (OUT / "apply.log").write_text(applied.stdout + applied.stderr)
        impaired = run(DOCKER + ["exec", source, "ping", "-c", "5", "-i", "0.2", "edge-link"])
        (OUT / "impaired-ping.log").write_text(impaired.stdout + impaired.stderr)
        teardown = run(DOCKER + ["exec", source, "bash", "/tmp/calibrate.sh", "/tmp/profile.json", "--yes", "--teardown"])
        (OUT / "teardown.log").write_text(teardown.stdout + teardown.stderr)
        after = run(DOCKER + ["exec", source, "ping", "-c", "5", "-i", "0.2", "edge-link"])
        (OUT / "after-ping.log").write_text(after.stdout + after.stderr)
        before_ms, impaired_ms, after_ms = map(avg_ms, (baseline.stdout, impaired.stdout, after.stdout))
        passed = impaired_ms - before_ms >= 25 and abs(after_ms - before_ms) < 10
        summary = {
            "purpose": "isolated one-way netem functional smoke, not cluster edge calibration",
            "baseline_avg_ms": before_ms, "impaired_avg_ms": impaired_ms,
            "after_teardown_avg_ms": after_ms, "pass": passed,
        }
        (OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        print(f"Evidence: {OUT}")
        print(json.dumps(summary, indent=2))
        return 0 if passed else 1
    finally:
        run(DOCKER + ["rm", "-f", source, peer], check=False)
        if created:
            run(DOCKER + ["network", "rm", network], check=False)


if __name__ == "__main__":
    raise SystemExit(main())
