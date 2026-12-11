#!/usr/bin/env python3
"""Prepare a reproducible 24 h -> 24 min *shape* from Huawei's 2023 trace.

This does not calibrate testbed capacity. ``--peak-hz`` is an explicit
provisional rate cap; the output is local pilot input until that cap is
derived from a measured capacity and the campaign methodology is updated.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

SOURCE_URL = "https://drive.google.com/file/d/11XC-gLyg1hYr39qT-oKDwzkpvseRdDIv/view"
SECONDS_PER_DAY = 86_400
COMPRESSION = 60


def compress_counts(counts: list[int]) -> list[int]:
    """Sum each source minute into one replay second; never interpolate."""
    if len(counts) % COMPRESSION:
        raise ValueError("source length must be a whole number of minutes")
    return [sum(counts[i:i + COMPRESSION]) for i in range(0, len(counts), COMPRESSION)]


def read_day(archive: Path, day: int, function: int) -> list[int]:
    member = f"requests_second/day_{day:03d}.csv"
    counts: list[int] = []
    with ZipFile(archive) as zipped, zipped.open(member) as raw:
        rows = csv.DictReader((line.decode("utf-8") for line in raw))
        if str(function) not in (rows.fieldnames or []):
            raise ValueError(f"function {function} absent from {member}")
        for row in rows:
            second = len(counts)
            if int(row["day"]) != day or int(row["time"]) != day * SECONDS_PER_DAY + second:
                raise ValueError(f"non-contiguous day/time at second {second}")
            count = int(row[str(function)] or "0")
            if count < 0:
                raise ValueError(f"negative request count at second {second}")
            counts.append(count)
    if len(counts) != SECONDS_PER_DAY:
        raise ValueError(f"expected {SECONDS_PER_DAY} source seconds, found {len(counts)}")
    return counts


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--day", type=int, default=0)
    parser.add_argument("--function", type=int, default=28)
    parser.add_argument("--peak-hz", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.peak_hz <= 0:
        parser.error("--peak-hz must be positive")
    counts = read_day(args.archive, args.day, args.function)
    minute_totals = compress_counts(counts)
    raw_peak = max(minute_totals)
    if raw_peak == 0:
        parser.error("selected function has no requests in this day")
    factor = args.peak_hz / raw_peak
    rates = [round(value * factor) for value in minute_totals]
    if len(rates) != 1440 or max(rates) != args.peak_hz:
        raise AssertionError("invalid 24 h -> 24 min compression")
    metadata = {
        "source_url": SOURCE_URL,
        "source_sha256": sha256(args.archive),
        "member": f"requests_second/day_{args.day:03d}.csv",
        "function_id": args.function,
        "source_granularity_seconds": 1,
        "source_seconds": len(counts),
        "compression": "sum 60 source seconds into one replay second",
        "replay_seconds": len(rates),
        "source_total_requests": sum(counts),
        "source_max_requests_per_minute": raw_peak,
        "provisional_peak_hz": args.peak_hz,
        "scale_factor": factor,
        "replay_mean_hz": sum(rates) / len(rates),
        "replay_zero_seconds": rates.count(0),
        "campaign_ready": False,
        "reason": "peak rate is an explicit pilot cap, not a measured testbed-capacity calibration",
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    rate_text = json.dumps(rates) + "\n"
    args.out.write_text(rate_text)
    metadata["rate_sha256"] = hashlib.sha256(rate_text.encode()).hexdigest()
    args.out.with_suffix(".provenance.json").write_text(json.dumps(metadata, indent=2) + "\n")
    print(json.dumps(metadata, indent=2))


if __name__ == "__main__":
    main()
