#!/usr/bin/env python3
"""Paced, open-loop QoS 1 MQTT load over explicit Smart City Twin Instance identities.

The configured rate is the TOTAL published rate. Each observed instance gets
one update at its declared nominal period; remaining slots stress the parking
spot. This keeps the ODTE denominator grounded in an actual schedule while
preserving the scenario's ramp/burst arrival rate. A dropout suppresses a
fixed subset of Streetlight publishers at their source.

Campaign 2 (ADR-0029): a profile with ``"rate_is_load_only": true`` gives the
parking spot's OWN rate, with the device cadence on top, so a duty-cycle
idle phase can mean no load at all. Parking spot events carry ``work_ms``
(the scenario's ``generator.queue.work_ms``), the CPU time each twin spins
per event, which a work-scaling injection multiplies for its window. At exit
one ``PUBLISHED <interface> <count>`` line per interface is printed, the
denominator of the harness's completion ratio.

Campaign 4 (ADR-0040 Decision 2): ``generator.queue.load_interfaces`` names
several loaded interfaces, each with its own load-only profile and
``work_ms``, published as that interface's own device instances from this
one process (findings item 49: one publisher, one schedule). A scenario
without it (``load_interface``, campaigns 2 and 3) keeps the single-interface
schedule exactly, which ``test_smart_city_workload`` pins.

Publishing is open-loop (ADR-0022, replay.PipelinedPublisher): messages go
out on schedule and PUBACKs are matched as they arrive, so a slow
acknowledgement cannot delay the offered load behind it.
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from replay import PipelinedPublisher, connect

ROOT = Path(__file__).resolve().parents[3]
PARKING_SPOT = "ngsi-ld-city-parkingspot"


class LoadSpec(NamedTuple):
    """One loaded interface: its own load-only rate profile and work_ms."""

    interface: str
    profile: dict
    work_ms: float | None


def load_specs(scenario: dict) -> tuple[list[LoadSpec], bool]:
    """The scenario's loaded interfaces, and whether it is the single-interface
    form of campaigns 2 and 3 (``True``), whose schedule is
    :func:`identities_for_second`'s, unchanged.

    ``generator.queue.load_interfaces`` (campaign 4, ADR-0040 Decision 2)
    lists ``{interface, work_ms, arrival_rate_profile}``; the first entry's
    profile is the scenario's ``arrival_rate_profile``. Every profile is that
    interface's own rate (``rate_is_load_only``), and each interface's events
    are published as its own device instances.
    """
    queue = (scenario.get("generator") or {}).get("queue") or {}
    profile = scenario["arrival_rate_profile"]
    entries = queue.get("load_interfaces")
    if not entries:
        return [LoadSpec(queue.get("load_interface", PARKING_SPOT), profile, queue.get("work_ms"))], True
    specs = []
    for index, entry in enumerate(entries):
        own = profile if index == 0 else entry.get("arrival_rate_profile", profile)
        if not own.get("rate_is_load_only"):
            raise ValueError(f"loaded interface {entry['interface']!r}: a multi-interface profile must be rate_is_load_only")
        specs.append(LoadSpec(entry["interface"], own, entry.get("work_ms")))
    if len({spec.interface for spec in specs}) != len(specs):
        raise ValueError("a loaded interface is listed twice")
    return specs, False


def arrival_phase(seed: int) -> float:
    """Stable within-second phase shared by an A/B pair, varied by block."""
    return 0.1 + (seed % 801) / 1000.0


def rate_at_second(profile: dict, second: int, duration: int) -> float:
    kind = profile["type"]
    if kind == "staircase":
        # Calibration pilot: [{rate_hz, seconds}, ...], holding the last step.
        elapsed = 0
        for step in profile["steps"]:
            elapsed += int(step["seconds"])
            if second < elapsed:
                return float(step["rate_hz"])
        return float(profile["steps"][-1]["rate_hz"])
    if kind == "burst_ramp":
        # Repeated cycles: a ramp from the base to ramp_to_hz, then a hold at
        # hold_rate_hz, then back to the base.
        base = float(profile["base_rate_hz"])
        ramp, hold = int(profile["ramp_seconds"]), int(profile["hold_seconds"])
        for k in range(int(profile["cycles"])):
            start = int(profile["first_onset_seconds"]) + k * int(profile["spacing_seconds"])
            if start <= second < start + ramp:
                return base + (float(profile["ramp_to_hz"]) - base) * (second - start + 0.5) / ramp
            if start + ramp <= second < start + ramp + hold:
                return float(profile["hold_rate_hz"])
        return base
    if kind == "duty_cycle":
        # Active/idle segments after a first onset; idle_rate_hz 0 means idle.
        first = int(profile["first_onset_seconds"])
        if second < first:
            return float(profile.get("idle_rate_hz", 0.0))
        period = int(profile["active_seconds"]) + int(profile["idle_seconds"])
        active = (second - first) % period < int(profile["active_seconds"])
        return float(profile["active_rate_hz"]) if active else float(profile.get("idle_rate_hz", 0.0))
    if kind == "ramp":
        return float(profile["start_rate_hz"]) + (
            float(profile["end_rate_hz"]) - float(profile["start_rate_hz"])
        ) * (second + 0.5) / duration
    if kind == "burst":
        baseline = float(profile["baseline_rate_hz"])
        burst = float(profile["burst_rate_hz"])
        burst_seconds = int(profile["burst_duration_seconds"])
        burst_count = int(profile["burst_count"])
        baseline_seconds = duration - burst_seconds * burst_count
        if baseline_seconds <= 0:
            raise ValueError("burst windows exceed scenario duration")
        # Integer boundaries preserve the full duration, including any
        # remainder in the final baseline interval.
        segment = baseline_seconds // (burst_count + 1)
        if segment <= 0:
            raise ValueError("baseline intervals are empty")
        for index in range(burst_count):
            start = (index + 1) * segment + index * burst_seconds
            if start <= second < start + burst_seconds:
                return burst
        return baseline
    raise ValueError(f"unsupported Smart City profile {kind!r}")


def lead_in_profile(profile: dict, duration: int, cadence: dict, seconds: int) -> dict:
    """The constant profile a lead-in of ``seconds`` publishes at.

    The collector's ODTE window starts empty after the idle gap before a
    run; campaign 1 measured that warm-up in every arm (04/10/2026). The
    lead-in holds the rate the scenario starts at, so it neither anticipates
    a burst nor ramps, and its length must be a multiple of every nominal
    period, so each device keeps its own cadence across the join into the
    measured run.
    """
    if seconds <= 0:
        raise ValueError("--lead-in must be positive")
    periods = sorted({int(v["nominal_period_seconds"]) for v in cadence["interfaces"].values()})
    if any(seconds % period for period in periods):
        raise ValueError(f"--lead-in {seconds} is not a multiple of every nominal period {periods}")
    start_rate = rate_at_second(profile, 0, duration)
    held = {"type": "ramp", "start_rate_hz": start_rate, "end_rate_hz": start_rate}
    if profile.get("rate_is_load_only"):
        held["rate_is_load_only"] = True
    return held


def work_ms_at(base_work_ms: float | None, second: int, *, start: int, seconds: int, factor: float) -> float | None:
    """The synthetic work per parking spot event at ``second``: the scenario's
    base, multiplied by ``factor`` inside a work-scaling window."""
    if base_work_ms is None:
        return None
    if seconds and start <= second < start + seconds:
        return base_work_ms * factor
    return base_work_ms


def due_instances(
    inventory: dict, cadence: dict, second: int, *, loaded: frozenset[str] = frozenset({PARKING_SPOT}),
) -> list[str]:
    """Cadence updates due at ``second`` for every measured interface that is
    not loaded (a loaded interface's own profile covers its instances)."""
    grouped: dict[str, list[str]] = {}
    for item in inventory["items"]:
        interface = item["spec"]["interface"]
        if interface in cadence["interfaces"] and interface not in loaded:
            grouped.setdefault(interface, []).append(item["metadata"]["name"])
    due = []
    for interface, names in sorted(grouped.items()):
        names.sort()
        period = int(cadence["interfaces"][interface]["nominal_period_seconds"])
        if period < len(names):
            raise ValueError(f"cannot stagger {len(names)} {interface} instances over {period}s")
        for index, name in enumerate(names):
            phase = (index * period) // len(names)
            if second % period == phase:
                due.append(name)
    return due


def identities_for_second(
    inventory: dict, cadence: dict, profile: dict, second: int, duration: int,
    *, dropout_start: int = 0, dropout_seconds: int = 0, dropout_fraction: float = 0.2,
    seed: int = 0,
) -> list[str]:
    parking = sorted(
        item["metadata"]["name"] for item in inventory["items"]
        if item["spec"]["interface"] == "ngsi-ld-city-parkingspot"
    )
    if not parking:
        raise ValueError("inventory has no parking spot for the load path")
    # Round the cumulative integral, not each one-second rate, so fractional
    # ramps do not accumulate systematic count error.
    wanted = round(sum(rate_at_second(profile, s, duration) for s in range(second + 1)))
    previous = round(sum(rate_at_second(profile, s, duration) for s in range(second)))
    count = wanted - previous
    due = due_instances(inventory, cadence, second)
    scheduled_count = len(due)
    if profile.get("rate_is_load_only"):
        # The profile is the parking spot's own rate; device cadence is extra.
        scheduled_count, count = 0, count
    elif scheduled_count > count:
        raise ValueError(f"second {second}: {scheduled_count} scheduled updates exceed {count} load slots")
    if dropout_seconds and dropout_start <= second < dropout_start + dropout_seconds:
        # The registered fraction of Streetlight devices stops. Nothing
        # backfills their slots: missing updates are the degradation.
        droppable = {
            item["metadata"]["name"] for item in inventory["items"]
            if item["spec"]["interface"] == "ngsi-ld-city-streetlight"
        }
        if not 0 < dropout_fraction <= 1:
            raise ValueError("dropout_fraction must be in (0, 1]")
        dropped = set(sorted(droppable)[:round(len(droppable) * dropout_fraction)])
        due = [name for name in due if name not in dropped]
    return due + [parking[(seed + second + index) % len(parking)] for index in range(count - scheduled_count)]


def _count_at(profile: dict, second: int, duration: int) -> int:
    """Events due at ``second``: the rounded cumulative integral's step."""
    wanted = round(sum(rate_at_second(profile, s, duration) for s in range(second + 1)))
    previous = round(sum(rate_at_second(profile, s, duration) for s in range(second)))
    return wanted - previous


def _drop(inventory: dict, due: list[str], second: int, *, start: int, seconds: int, fraction: float) -> list[str]:
    if not (seconds and start <= second < start + seconds):
        return due
    if not 0 < fraction <= 1:
        raise ValueError("dropout_fraction must be in (0, 1]")
    droppable = sorted(
        item["metadata"]["name"] for item in inventory["items"]
        if item["spec"]["interface"] == "ngsi-ld-city-streetlight"
    )
    dropped = set(droppable[:round(len(droppable) * fraction)])
    return [name for name in due if name not in dropped]


def identities_for_second_multi(
    inventory: dict, cadence: dict, specs: list[LoadSpec], second: int, duration: int,
    *, dropout_start: int = 0, dropout_seconds: int = 0, dropout_fraction: float = 0.2,
    seed: int = 0,
) -> list[str]:
    """Several loaded interfaces (campaign 4, ADR-0040 Decision 2).

    Each loaded interface publishes its own profile's count as its OWN
    device instances, rotated by the shared seed; every other measured
    interface keeps its nominal cadence. Within the second each group is
    spread evenly and the groups are interleaved by position, so one
    interface's events are not all bunched at the start of the second.
    """
    groups: list[list[str]] = []
    loaded = frozenset(spec.interface for spec in specs)
    due = due_instances(inventory, cadence, second, loaded=loaded)
    groups.append(_drop(inventory, due, second, start=dropout_start, seconds=dropout_seconds,
                        fraction=dropout_fraction))
    for spec in specs:
        names = sorted(
            item["metadata"]["name"] for item in inventory["items"] if item["spec"]["interface"] == spec.interface
        )
        if not names:
            raise ValueError(f"inventory has no {spec.interface} instance for the load path")
        count = _count_at(spec.profile, second, duration)
        groups.append([names[(seed + second + index) % len(names)] for index in range(count)])
    slots = sorted(
        ((index + 0.5) / len(group), order, index, name)
        for order, group in enumerate(groups) for index, name in enumerate(group)
    )
    return [name for *_, name in slots]


def plan_second(
    inventory: dict, cadence: dict, specs: list[LoadSpec], legacy: bool, second: int, duration: int,
    *, dropout_start: int = 0, dropout_seconds: int = 0, dropout_fraction: float = 0.2, seed: int = 0,
    work_scale_start: int = 0, work_scale_seconds: int = 0, work_scale_factor: float = 1.0,
) -> list[tuple[str, float | None]]:
    """``(instance, work_ms or None)`` per event of ``second``, in publish
    order: the whole schedule the main loop sends.

    A single-interface (``legacy``) scenario keeps campaigns 2 and 3's
    schedule exactly: identities from :func:`identities_for_second` (load on
    the parking spot), ``work_ms`` on the declared ``load_interface``.
    """
    by_name = {item["metadata"]["name"]: item["spec"]["interface"] for item in inventory["items"]}
    work = {
        spec.interface: work_ms_at(spec.work_ms, second, start=work_scale_start,
                                   seconds=work_scale_seconds, factor=work_scale_factor)
        for spec in specs
    }
    if legacy:
        names = identities_for_second(
            inventory, cadence, specs[0].profile, second, duration,
            dropout_start=dropout_start, dropout_seconds=dropout_seconds, dropout_fraction=dropout_fraction,
            seed=seed,
        )
    else:
        names = identities_for_second_multi(
            inventory, cadence, specs, second, duration,
            dropout_start=dropout_start, dropout_seconds=dropout_seconds, dropout_fraction=dropout_fraction,
            seed=seed,
        )
    return [(name, work.get(by_name[name])) for name in names]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario_id")
    parser.add_argument("--scenarios", type=Path, default=ROOT / "experiments/matrix/scenarios.json")
    parser.add_argument("--inventory", type=Path)
    parser.add_argument("--cadence", type=Path, default=ROOT / "experiments/scenarios/smart-city-cadence.json")
    parser.add_argument("--host", default="127.0.0.1", help="host port-forward to RabbitMQ")
    parser.add_argument("--port", type=int, default=18883)
    parser.add_argument("--seed", type=int, default=0, help="shared A/B block seed for parking identity rotation")
    parser.add_argument("--seconds-limit", type=int, help="bounded functional pilot only")
    parser.add_argument(
        "--lead-in", type=int, metavar="SECONDS",
        help="publish for SECONDS at the profile's starting rate, with no burst or injection, so the "
             "ODTE collector's window is full when the measured run starts (harness lead-in)",
    )
    parser.add_argument("--blackout-start", type=int, default=0)
    parser.add_argument("--blackout-seconds", type=int, default=0)
    parser.add_argument("--drop-fraction", type=float, default=0.2)
    parser.add_argument("--injection-id", default="device-dropout")
    parser.add_argument("--work-scale-start", type=int, default=0)
    parser.add_argument("--work-scale-seconds", type=int, default=0)
    parser.add_argument("--work-scale-factor", type=float, default=1.0)
    parser.add_argument("--max-lag-ms", type=float, default=100.0)
    parser.add_argument("--ack-grace-seconds", type=float, default=10.0,
                        help="how long to wait for outstanding PUBACKs after the last publish")
    args = parser.parse_args()
    scenarios = json.loads(args.scenarios.read_text())["scenarios"]
    scenario = next((entry for entry in scenarios if entry["id"] == args.scenario_id), None)
    if scenario is None:
        parser.error(f"unknown scenario {args.scenario_id!r}")
    duration = int(scenario["duration_seconds"])
    if args.seconds_limit is not None:
        if args.seconds_limit <= 0:
            parser.error("--seconds-limit must be positive")
        duration = min(duration, args.seconds_limit)
    neighbourhoods = 5 if scenario["workload"].endswith("5n") else 1
    inventory_path = args.inventory or ROOT / f"experiments/scenarios/smart-city-{neighbourhoods}n-instances.json"
    inventory = json.loads(inventory_path.read_text())
    cadence = json.loads(args.cadence.read_text())
    by_name = {item["metadata"]["name"]: item["spec"]["interface"] for item in inventory["items"]}
    if len(by_name) != len(inventory["items"]) or not all(
        interface in by_name.values() for interface in cadence["interfaces"]
    ):
        parser.error("inventory lacks unique identities for every measured interface")
    try:
        specs, legacy = load_specs(scenario)
    except ValueError as exc:
        parser.error(str(exc))
    if any(spec.interface not in cadence["interfaces"] for spec in specs):
        parser.error("every loaded interface needs a payload in the cadence file")
    if args.lead_in is not None:
        if args.blackout_seconds or args.seconds_limit is not None:
            parser.error("--lead-in cannot carry an injection or a seconds limit")
        try:
            # Each loaded interface holds its own starting rate.
            specs = [spec._replace(profile=lead_in_profile(spec.profile, duration, cadence, args.lead_in))
                     for spec in specs]
        except ValueError as exc:
            parser.error(str(exc))
        duration = args.lead_in
    if args.blackout_seconds and args.blackout_start + args.blackout_seconds > duration:
        parser.error("blackout must fit within the run duration")
    if args.work_scale_seconds:
        if args.lead_in is not None:
            parser.error("--lead-in cannot carry a work-scaling injection")
        if args.work_scale_factor <= 0:
            parser.error("--work-scale-factor must be positive")
        if args.work_scale_start + args.work_scale_seconds > duration:
            parser.error("work-scaling window must fit within the run duration")
    published_by_interface: dict[str, int] = {}
    published = 0
    max_lag = 0.0
    publisher: PipelinedPublisher | None = None
    try:
        with socket.create_connection((args.host, args.port), timeout=5) as connection:
            connection.settimeout(5)
            connect(connection, f"ktwin-workload-{int(time.time())}")
            publisher = PipelinedPublisher(connection)
            start = time.monotonic()
            phase = arrival_phase(args.seed)
            for second in range(duration):
                if args.blackout_seconds and second == args.blackout_start:
                    time.sleep(max(0, start + second - time.monotonic()))
                    print(f"INJECTION {args.injection_id} onset {time.time()}", flush=True)
                if args.blackout_seconds and second == args.blackout_start + args.blackout_seconds:
                    time.sleep(max(0, start + second - time.monotonic()))
                    print(f"INJECTION {args.injection_id} recovery {time.time()}", flush=True)
                if args.work_scale_seconds and second == args.work_scale_start:
                    time.sleep(max(0, start + second - time.monotonic()))
                    print(f"INJECTION {args.injection_id} onset {time.time()}", flush=True)
                if args.work_scale_seconds and second == args.work_scale_start + args.work_scale_seconds:
                    time.sleep(max(0, start + second - time.monotonic()))
                    print(f"INJECTION {args.injection_id} recovery {time.time()}", flush=True)
                identities = plan_second(
                    inventory, cadence, specs, legacy, second, int(scenario["duration_seconds"]),
                    dropout_start=args.blackout_start, dropout_seconds=args.blackout_seconds,
                    dropout_fraction=args.drop_fraction, seed=args.seed,
                    work_scale_start=args.work_scale_start, work_scale_seconds=args.work_scale_seconds,
                    work_scale_factor=args.work_scale_factor,
                )
                for index, (name, work_ms) in enumerate(identities):
                    target = start + second + (index + phase) / max(len(identities), 1)
                    time.sleep(max(0, target - time.monotonic()))
                    lag = time.monotonic() - target
                    max_lag = max(max_lag, lag)
                    if lag * 1000 > args.max_lag_ms:
                        raise RuntimeError(f"schedule lag {lag * 1000:.1f} ms exceeds {args.max_lag_ms} ms")
                    interface = by_name[name]
                    body = dict(cadence["interfaces"][interface]["payload"])
                    body["timestamp"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                    body["msg_count"] = published
                    if work_ms is not None:
                        body["work_ms"] = work_ms
                    topic = f"ktwin.real.{interface}.{name}"
                    publisher.publish(topic, json.dumps(body, separators=(",", ":")).encode())
                    published += 1
                    published_by_interface[interface] = published_by_interface.get(interface, 0) + 1
            time.sleep(max(0, start + duration - time.monotonic()))
            if args.blackout_seconds and args.blackout_start + args.blackout_seconds == duration:
                print(f"INJECTION {args.injection_id} recovery {time.time()}", flush=True)
            if args.work_scale_seconds and args.work_scale_start + args.work_scale_seconds == duration:
                print(f"INJECTION {args.injection_id} recovery {time.time()}", flush=True)
            unacked = publisher.drain(args.ack_grace_seconds)
            if publisher.error is not None:
                raise RuntimeError(f"acknowledgement reader failed: {publisher.error}")
            connection.sendall(b"\xe0\x00")
    except Exception as exc:
        print(f"workload publisher error: {exc}", file=sys.stderr)
        _print_published(published_by_interface)
        acked = publisher.acked if publisher is not None else 0
        print(f"pub_succ(total): {acked}")
        print(f"pub_fail(total): {max(1, published - acked)}")
        return 1
    _print_published(published_by_interface)
    print(f"pub_succ(total): {publisher.acked}")
    print(f"pub_fail(total): {unacked}")
    print(f"max_schedule_lag_ms: {max_lag * 1000:.3f}")
    print(publisher.latency_summary())
    return 0


def _print_published(counts: dict[str, int]) -> None:
    """``PUBLISHED <interface> <count>`` per interface: what was sent, so the
    harness can divide completions by it."""
    for interface in sorted(counts):
        print(f"PUBLISHED {interface} {counts[interface]}", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
