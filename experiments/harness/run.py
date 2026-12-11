"""Orchestrate one run, and a whole campaign, and write run records that
conform to :mod:`analysis.io`'s schema.

One run: preflight -> start load -> collect -> fidelity -> write a run
record. A campaign: expand the matrix (harness.matrix), walk the plan,
skip already-completed runs (resume), write a campaign manifest.

CLI::

    python3 -m harness.run --matrix experiments/matrix/run-matrix.json \\
        --seed 42 --dry-run [--only <cell-id>] [--out experiments/runs]

**Record placement** (a deliberate resolution of two constraints): the
canonical, schema-conformant run record is written flat at
``<out>/<run_id>.json`` -- this is what makes
``analysis.io.load_run_records(<out>)`` work out of the box, since that
loader globs ``*.json`` directly inside the given directory, not
recursively, and the already-wired ``make analyse`` target depends on that.
Supplementary artefacts for a run (nothing is currently written there in
dry-run, since there is nothing real to save) would go under
``<out>/<run_id>/``. The campaign manifest is written under
``<out>/_campaign/`` specifically so it is *not* picked up by that same
non-recursive glob (a manifest is not a run record, and validating it as one
would raise).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import socket
import sys
import threading
import time
import yaml
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlparse

from ktwin_common.httpclient import HttpClient, HttpError
from ktwin_common.timeutil import Clock, SystemClock, format_rfc3339

from . import campaign2, campaign4, collect, energy, inject, live, outages
from .campaign4 import CAMPAIGN4_METRICS, EAC_ONLY_METRICS
from .fidelity import FidelityReport, evaluate_fidelity
from .live import CollectionConfig, LiveRunData
from .matrix import MatrixBundle, PlannedRun, ScenarioDef, SystemDef, expand_plan, load_bundle
from .preflight import PreflightContext, real_is_root as _is_root, real_read_text as _real_read_text, run_all as run_preflight
from .runner import CommandRunner, CompletedCommand, DryRunRunner, SubprocessRunner

__all__ = [
    "CampaignResult",
    "DEFAULT_WINDOW_SECONDS",
    "LoadPlan",
    "build_load_commands",
    "build_load_plan",
    "main",
    "run_campaign",
    "run_one",
]

# ADR-0005 SS3's default window and ADR-0009's first-window discard length.
DEFAULT_WINDOW_SECONDS = 300.0

# The HTTP entry point load is pointed at. Overridden per campaign with
# ``--target-url``; the default is the in-cluster Kourier ingress, which is
# what a k6 pod inside the cluster resolves. A generator running on the host
# (the cpuset-isolated arrangement docs/evaluation.md actually specifies)
# passes the node's ingress address instead.
DEFAULT_TARGET_URL = "http://kourier-internal.kourier-system.svc.cluster.local"

# Where the MQTT publishers connect when ``--mqtt-target`` is not given: the
# host port-forward docs/reproduction.md used to require. A campaign should
# pass a NodePort address instead (ktwin-bringup/host-load-endpoints.yaml),
# which keeps kubectl port-forward out of the load path.
DEFAULT_MQTT_TARGET = "127.0.0.1:18883"


def parse_mqtt_target(value: str) -> tuple[str, int]:
    host, sep, port = value.rpartition(":")
    if not sep or not host or not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(f"MQTT target must be host:port, got {value!r}")
    return host, int(port)

_SYNTHETIC_GIT_SHA = "0000000synthetic"  # matches analysis.io.generate_synthetic_run_records exactly


def _intended_rate_hz(profile: Mapping[str, Any] | None, *, duration_seconds: float | None = None) -> float:
    if profile is None:
        return 1.0
    kind = profile.get("type")
    if kind == "ramp":
        return (float(profile["start_rate_hz"]) + float(profile["end_rate_hz"])) / 2.0
    if kind == "burst":
        return float(live.intended_rate_hz(profile, duration_seconds=duration_seconds).value or 1.0)
    if kind == "trace_replay":
        return 10.0  # nominal placeholder; trace-replay has no single fixed target rate
    return 1.0


def _k6_env_flags(scenario: ScenarioDef, *, target_url: str, arrival_seed: int | None = None) -> list[str]:
    """The ``--env`` pairs that turn one k6 script into *this* scenario's
    load shape.

    The scripts under ``experiments/configs/k6/`` read every rate, duration
    and target from ``__ENV``; without these the scripts fall back to their
    own checked-in defaults, which belong to whichever scenario happened to
    be written first. Passing them explicitly is what makes one script
    serve every scenario of that shape, and what keeps
    ``experiments/matrix/scenarios.json`` the single source of truth for
    the load profile (``src/tests/test_manifests.py`` cross-checks the two).
    """
    profile = scenario.arrival_rate_profile or {}
    flags = [
        "--env", f"TARGET_URL={target_url}",
        "--env", f"DURATION_SECONDS={int(scenario.duration_seconds)}",
    ]
    if arrival_seed is not None:
        flags += ["--env", f"ARRIVAL_OFFSET_MS={arrival_seed % 900}"]
    kind = profile.get("type")
    if kind == "ramp":
        flags += [
            "--env", f"START_RATE_HZ={profile['start_rate_hz']}",
            "--env", f"END_RATE_HZ={profile['end_rate_hz']}",
        ]
    elif kind == "burst":
        flags += [
            "--env", f"BASELINE_RATE_HZ={profile['baseline_rate_hz']}",
            "--env", f"BURST_RATE_HZ={profile['burst_rate_hz']}",
            "--env", f"BURST_DURATION_SECONDS={profile['burst_duration_seconds']}",
            "--env", f"BURST_COUNT={profile['burst_count']}",
        ]
    elif kind == "trace_replay":
        rate_file = (scenario.generator.get("http") or {}).get("rate_file")
        if rate_file:
            flags += ["--env", f"RATE_FILE={rate_file}"]
    return flags


@dataclass(frozen=True)
class LoadPlan:
    """The run's load, split into the part that defines the measurement
    window and the part that must stay outside it.

    ``primary`` commands run **concurrently**: a scenario with an HTTP and a
    queue generator asks for both at once, and the run's window is exactly
    that phase. Until 13/09/2026 every load command ran back to back
    (``[runner.run(cmd) for cmd in commands]``), so a 900 s scenario with two
    generators produced a 1800 s window in which the two loads never
    coincided -- and a device-dropout injector firing 300 s in would have
    fired while no device was publishing at all (ADR-0018).

    ``cross_check`` runs **after** the window closes. The wrk2 cross-check
    offers its own load at the same rate, so running it alongside k6 would
    double the offered rate and measure a scenario nobody registered; leaving
    it inside the window would put a second generator's traffic inside every
    range query.
    """

    primary: tuple[tuple[str, ...], ...] = ()
    cross_check: tuple[tuple[str, ...], ...] = ()

    def all_commands(self) -> list[list[str]]:
        return [list(c) for c in (*self.primary, *self.cross_check)]


DEFAULT_SMART_CITY_CADENCE = "experiments/scenarios/smart-city-cadence.json"


def _cadence_flags(queue_cfg: Mapping[str, Any]) -> list[str]:
    """``--cadence`` when the scenario names a cadence other than the
    publisher's default. Until 05/10/2026 the scenario's queue ``config`` was
    never passed at all, so every scenario ran the default cadence whatever
    it declared; campaign 1's scenarios all declared the default, so nothing
    it measured changed, and their argv stays the same."""
    config = queue_cfg.get("config")
    if not config or str(config) == DEFAULT_SMART_CITY_CADENCE:
        return []
    return ["--cadence", str(config)]


def _mqtt_target_flags(mqtt_target: str | None) -> list[str]:
    """``--host``/``--port`` for the Python MQTT publishers, or nothing, in
    which case they fall back to their own default (DEFAULT_MQTT_TARGET)."""
    if mqtt_target is None:
        return []
    host, port = parse_mqtt_target(mqtt_target)
    return ["--host", host, "--port", str(port)]


def build_load_plan(
    scenario: ScenarioDef,
    *,
    target_url: str = DEFAULT_TARGET_URL,
    injection: inject.InjectionPlan | None = None,
    arrival_seed: int | None = None,
    mqtt_target: str | None = None,
) -> LoadPlan:
    """The external commands one run of ``scenario`` would invoke, for real,
    to start load generation -- every one goes through
    :class:`CommandRunner`, so this function only ever builds argv lists,
    never runs anything itself.

    Two things here were wrong until they were checked against the real
    tools (12/09/2026), both invisible to a dry run because
    :class:`DryRunRunner` never executes what it is handed:

    - ``k6 run ... --summary-export -`` would have written a *file named*
      ``-``: ``--summary-export`` takes a path and is deprecated in favour
      of ``handleSummary``, which these scripts already export. The summary
      is read from stdout instead, with ``--quiet`` suppressing the
      progress output that would otherwise interleave with it.
    - the wrk2 cross-check was invoked as ``bash invoke.sh`` with no
      arguments at all, while that script requires
      ``<target-url> <duration-seconds> <rate-per-second>`` and exits 1
      without them -- so the cross-check could never have run.

    A ``device_dropout`` injection splits the queue generator into two
    concurrent shards -- the devices that keep publishing and the fraction
    that drops out -- because that injector is carried by the publisher
    itself rather than fired at it (:mod:`harness.inject`).
    """
    primary: list[tuple[str, ...]] = []
    cross_check: list[tuple[str, ...]] = []
    generator = scenario.generator
    http_cfg = generator.get("http")
    if http_cfg:
        primary.append(
            ("k6", "run", "--quiet", str(http_cfg["config"]), *_k6_env_flags(
                scenario, target_url=target_url, arrival_seed=arrival_seed
            ))
        )
        if http_cfg.get("cross_check_tool") == "wrk2":
            # wrk2 holds one fixed rate for the whole run (that is the point
            # of it: a constant-rate HdrHistogram cross-check), so a ramp or
            # burst profile is cross-checked at its duration-weighted mean,
            # which is also the rate the arrival-rate monitor compares
            # against -- see live.intended_rate_hz.
            rate = live.intended_rate_hz(
                scenario.arrival_rate_profile, duration_seconds=scenario.duration_seconds
            ).value
            cross_check.append(
                (
                    "bash",
                    str(http_cfg["cross_check_config"]),
                    target_url,
                    str(int(scenario.duration_seconds)),
                    str(int(rate)) if rate else "1",
                )
            )
    queue_cfg = generator.get("queue")
    if queue_cfg:
        if queue_cfg.get("tool") == "smart-city-mqtt":
            cmd = ["python3", "experiments/configs/mqtt-replay/smart_city.py", scenario.id]
            cmd += _mqtt_target_flags(mqtt_target)
            cmd += _cadence_flags(queue_cfg)
            if arrival_seed is not None:
                cmd += ["--seed", str(arrival_seed)]
            if injection is not None:
                if injection.type == "device_dropout":
                    cmd += [
                        "--blackout-start", str(int(injection.onset_seconds)),
                        "--blackout-seconds", str(int(injection.duration_seconds)),
                        "--drop-fraction", str(injection.target_fraction),
                        "--injection-id", injection.injector_id,
                    ]
                elif injection.type == "work_scaling":
                    cmd += [
                        "--work-scale-start", str(int(injection.onset_seconds)),
                        "--work-scale-seconds", str(int(injection.duration_seconds)),
                        "--work-scale-factor", str(injection.factor),
                        "--injection-id", injection.injector_id,
                    ]
                elif injection.mechanism != "command":
                    raise ValueError(f"Smart City publisher cannot carry {injection.type!r}")
            primary.append(tuple(cmd))
            return LoadPlan(primary=tuple(primary), cross_check=tuple(cross_check))
        if queue_cfg.get("tool") == "mqtt-replay":
            if injection is not None:
                raise ValueError("MQTT trace replay does not support an injector")
            primary.append((
                "python3", "experiments/configs/mqtt-replay/replay.py", str(queue_cfg["config"]),
                *_mqtt_target_flags(mqtt_target),
            ))
            return LoadPlan(primary=tuple(primary), cross_check=tuple(cross_check))
        base = ("bash", "experiments/configs/emqtt-bench/invoke.sh", str(queue_cfg["config"]))
        if injection is not None and injection.type == "device_dropout":
            primary.append((*base, *inject.shard_flags(injection, droppable=False)))
            primary.append((*base, *inject.shard_flags(injection, droppable=True)))
        else:
            primary.append(base)
    return LoadPlan(primary=tuple(primary), cross_check=tuple(cross_check))


def build_load_commands(
    scenario: ScenarioDef,
    *,
    target_url: str = DEFAULT_TARGET_URL,
    injection: inject.InjectionPlan | None = None,
) -> list[list[str]]:
    """Every load command of a run, in order, flattened -- the shape this
    returned before :class:`LoadPlan` existed, kept for callers that only
    want to see what would be invoked."""
    return build_load_plan(scenario, target_url=target_url, injection=injection).all_commands()


def _synthesize_run_data(planned: PlannedRun, scenario: ScenarioDef, *, window_seconds: float) -> dict[str, Any]:
    """Deterministic synthetic run data (throughput series, latencies, CPU
    fractions, ...), seeded from ``planned.seed`` -- SYNTHETIC, never a
    measurement. Produces a series that ramps for the first
    ``window_seconds`` then stabilises, so the default (unoverridden) case
    naturally reaches steady state and passes every fidelity monitor."""
    rng = random.Random(planned.seed)
    intended_rate_hz = _intended_rate_hz(
        scenario.arrival_rate_profile, duration_seconds=scenario.duration_seconds
    )
    sample_period_s = 5.0
    num_samples = max(int(scenario.duration_seconds / sample_period_s), 12)
    warmup_samples = max(int(window_seconds / sample_period_s), 1)
    series: list[float] = []
    for i in range(num_samples):
        if i < warmup_samples:
            level = intended_rate_hz * (0.3 + 0.7 * (i + 1) / warmup_samples)
        else:
            level = intended_rate_hz
        series.append(round(level + rng.gauss(0.0, intended_rate_hz * 0.01), 4))
    achieved_rate_hz = sum(series[warmup_samples:]) / max(len(series) - warmup_samples, 1)
    base_latency_ms = 20.0 + rng.uniform(0.0, 5.0)
    return {
        "intended_rate_hz": intended_rate_hz,
        "achieved_rate_hz": achieved_rate_hz,
        "queue_achieved_rate_hz": intended_rate_hz if scenario.generator.get("queue") else None,
        "throughput_series": series,
        "dropped_iterations": 0,
        "http_failed_rate": 0.0 if scenario.generator.get("http") else None,
        "queue_depth_samples": [round(rng.uniform(0.0, 5.0), 2) for _ in range(num_samples)],
        "ingress_queue_depth_samples": [round(rng.uniform(0.0, 2.0), 2) for _ in range(num_samples)],
        "max_queue_depth": 100.0,
        "generator_cpu_fraction": round(0.08 + rng.uniform(0.0, 0.05), 4),
        "sut_cpu_fraction": round(0.35 + rng.uniform(0.0, 0.1), 4),
        "max_generator_cpu_fraction": 0.5,
        "throttle_event_count": 0,
        "latency_p50_ms": round(base_latency_ms, 2),
        "latency_p90_ms": round(base_latency_ms * 1.6, 2),
        "latency_p95_ms": round(base_latency_ms * 2.0, 2),
        "latency_p99_ms": round(base_latency_ms * 3.1, 2),
        "cpu_seconds": round(scenario.duration_seconds * (0.35 + rng.uniform(0.0, 0.1)), 3),
        "events_processed": max(int(achieved_rate_hz * scenario.duration_seconds), 1),
        # The pre-registered metrics (docs/pre-registration.md), synthesised
        # here too so that `make dryrun` followed by `make analyse` still
        # exercises the WHOLE chain including the verdict table. Omitting
        # them would leave the newest and most consequential part of the
        # pipeline untested by the only end-to-end run this repository can
        # perform without a cluster. Every one is fabricated, like everything
        # else on this path, and every record says so.
        "odte_ge_target_fraction": round(0.90 + rng.uniform(0.0, 0.09), 4),
        "odte_ge_target_fraction_weakest": round(0.80 + rng.uniform(0.0, 0.15), 4),
        "manual_tuning_actions": 0.0,
        "manual_interventions": 0.0,
        "cold_start_to_serving_time": round(1.0 + rng.uniform(0.0, 1.0), 3),
        "reaction_time": round(10.0 + rng.uniform(0.0, 20.0), 3),
        "joules_per_event": round(0.01 + rng.uniform(0.0, 0.01), 6),
        # Campaign 2's metrics (ADR-0029), fabricated the same way and drawn
        # AFTER every earlier value, so the earlier synthetic values a seed
        # produces are unchanged.
        "e2e_latency_ms_p50": round(base_latency_ms * 1.5, 2),
        "e2e_latency_ms_p95": round(base_latency_ms * 3.0, 2),
        "e2e_latency_ms_p99": round(base_latency_ms * 4.5, 2),
        "processed_rate_hz": round(achieved_rate_hz * (0.98 + rng.uniform(0.0, 0.02)), 4),
        "completion_ratio": round(0.98 + rng.uniform(0.0, 0.02), 4),
        "twin_cpu_seconds": round(scenario.duration_seconds * (0.05 + rng.uniform(0.0, 0.02)), 3),
        "twin_pod_cpu_seconds": round(scenario.duration_seconds * (0.03 + rng.uniform(0.0, 0.01)), 3),
        "twin_cpu_seconds_per_event": round(0.002 + rng.uniform(0.0, 0.001), 6),
        "node_cpu_seconds": round(scenario.duration_seconds * (1.2 + rng.uniform(0.0, 0.3)), 3),
        "odte_ge_target_fraction_weakest_instance": round(0.75 + rng.uniform(0.0, 0.2), 4),
        "reaction_time_s": round(15.0 + rng.uniform(0.0, 30.0), 3),
        "reaction_censored": 0.0,
        # Campaign 3 (ADR-0036): only an EAC arm has controller metrics. No
        # rng draw, so every earlier synthetic value a seed produces is
        # unchanged.
        **({
            "eac_switches_to_microservice": 1.0,
            "eac_switches_to_serverless": 1.0,
            "eac_microservice_seconds": 900.0,
            "eac_actions": 2.0,
        } if planned.system.startswith("ours-") else {}),
        # Campaign 4 (harness.campaign4): no rng draw, so every earlier
        # synthetic value a seed produces is unchanged. Fabricated like
        # everything on this path; only an EAC arm gets the EAC metric.
        **_synthesize_campaign4(planned, scenario, achieved_rate_hz=achieved_rate_hz,
                                base_latency_ms=base_latency_ms),
    }


def _synthesize_campaign4(
    planned: PlannedRun, scenario: ScenarioDef, *, achieved_rate_hz: float, base_latency_ms: float,
) -> dict[str, float]:
    """SYNTHETIC campaign 4 values, derived deterministically from values the
    seed already produced. Never a measurement."""
    duration = float(scenario.duration_seconds)
    events = max(achieved_rate_hz * duration, 1.0)
    values = {
        "twin_pod_seconds": round(3 * duration, 3), "twin_pod_seconds_loaded": round(duration, 3),
        "twin_ready_pod_seconds": round(2.9 * duration, 3), "twin_ready_pod_seconds_loaded": round(0.97 * duration, 3),
        "twin_requested_cpu_core_seconds": round(0.75 * duration, 3),
        "twin_requested_cpu_core_seconds_loaded": round(0.25 * duration, 3),
        "twin_requested_memory_gb_seconds": round(0.4 * duration, 3),
        "twin_requested_memory_gb_seconds_loaded": round(0.13 * duration, 3),
        "twin_working_set_memory_gb_seconds": round(0.2 * duration, 3),
        "twin_working_set_memory_gb_seconds_loaded": round(0.07 * duration, 3),
        "pod_starts": 2.0, "pod_starts_loaded": 1.0, "pod_starts_never_ready": 0.0,
        "cold_start_to_ready_time_unbiased": 2.0,
        "twin_pod_cpu_seconds_raw_edges": round(0.03 * duration, 3),
        "twin_cpu_seconds_raw_edges": round(0.05 * duration, 3),
        "twin_cpu_seconds_with_broker_raw_edges": round(0.07 * duration, 3),
        "twin_cpu_seconds_loaded_raw_edges": round(0.02 * duration, 3),
        "rabbitmq_cpu_seconds": round(0.02 * duration, 3), "event_store_cpu_seconds": round(0.01 * duration, 3),
        "loaded_queue_ready_max": 2.0, "loaded_queue_unacked_max": 1.0,
        "completions_increase_legacy": round(events * 1.005, 3), "completions_raw_edges": round(events, 3),
        "completions_loaded_raw_edges": round(0.8 * events, 3),
        "processed_rate_hz_raw_edges": round(achieved_rate_hz, 4), "completion_ratio_raw_edges": 0.999,
        "eac_actions_raw_edges": 2.0,
        "e2e_latency_ms_p50_loaded_stress": round(base_latency_ms * 1.6, 2),
        "e2e_latency_ms_p95_loaded_stress": round(base_latency_ms * 3.2, 2),
        "e2e_latency_ms_p99_loaded_stress": round(base_latency_ms * 4.8, 2),
        "odte_ge_target_fraction_loaded_stress": 0.95,
        "odte_ge_target_fraction_loaded_stress_weakest_instance": 0.9,
        "within_td_share_loaded_stress": 0.99, "within_td_per_published_loaded": 0.98,
        "quota_saturated_seconds": 0.0, "failed_create_events": 0.0,
        "dispatcher_generation_changes": 0.0, "dispatcher_replicasets_created": 0.0,
        "manual_interventions_v4": 0.0,
    }
    # The secondary loaded interfaces' copies and the weakest over all loaded
    # interfaces: synthetic, so each copy is the primary's own value.
    for name in campaign4.secondary_loaded_metric_names(scenario.generator):
        base = name.removesuffix("_weakest_loaded") if name.endswith("_weakest_loaded") else name.rsplit("__", 1)[0]
        if base in values:
            values[name] = values[base]
    if not planned.system.startswith("ours-"):
        for name in EAC_ONLY_METRICS:
            values.pop(name)
    return values


def _discard_first_window(series: Sequence[float], *, duration_seconds: float, window_seconds: float) -> list[float]:
    """ADR-0009: 'Runs must discard the first window' (the ODTE Collector's
    in-memory window is lost on every restart, so the first window after
    any (re)start is a warm-up gap, never reported as a real ODTE value)."""
    if not series:
        return []
    sample_period_s = duration_seconds / len(series)
    discard_count = min(math.ceil(window_seconds / sample_period_s), len(series) - 1)
    return list(series[discard_count:])


@dataclass(frozen=True)
class RunOutcome:
    record: dict[str, Any]
    fidelity_report: FidelityReport


def _run_concurrently(
    commands: Sequence[Sequence[str]], *, runner: CommandRunner, timeout: float
) -> list[CompletedCommand]:
    """Run every command at once and return their results **in command
    order**, however they happened to finish.

    One thread per generator. ``subprocess.run`` spends its whole life
    waiting on a child, so the GIL is not the constraint here and a thread
    pool is the right shape: the alternative (``Popen`` handles managed by
    hand) would put process lifecycle into ``run.py`` and out of
    :class:`CommandRunner`, which is the one abstraction every external
    invocation in this package goes through.
    """
    if not commands:
        return []
    if len(commands) == 1:
        return [runner.run(list(commands[0]), timeout=timeout)]
    with ThreadPoolExecutor(max_workers=len(commands)) as pool:
        futures = [pool.submit(runner.run, list(cmd), timeout=timeout) for cmd in commands]
        return [future.result() for future in futures]


def build_lead_in_command(
    scenario: ScenarioDef, *, seconds: float, arrival_seed: int | None = None, mqtt_target: str | None = None,
) -> tuple[str, ...] | str:
    """The ODTE lead-in command for ``scenario``, or the reason there is none.

    The collector's ODTE is a sliding window that starts empty after the idle
    gap before each run, so in campaign 1 every instance's ODTE climbed from
    far below target to 1.0 over the first minutes of every run, in every
    arm, and that warm-up sat inside the ODTE metric and in front of the
    controller (04/10/2026). Publishing for one window at the scenario's
    starting rate first fills the window, and leaves the scenario's own
    timeline (a burst at t+156 s, a dropout at t+300 s) where it was.
    """
    queue_cfg = scenario.generator.get("queue")
    if not queue_cfg:
        return "the scenario has no queue generator, so nothing feeds the ODTE collector"
    if queue_cfg.get("tool") != "smart-city-mqtt":
        return f"queue generator {queue_cfg.get('tool')!r} has no lead-in mode"
    cmd = [
        "python3", "experiments/configs/mqtt-replay/smart_city.py", scenario.id,
        *_mqtt_target_flags(mqtt_target), *_cadence_flags(queue_cfg),
    ]
    if arrival_seed is not None:
        cmd += ["--seed", str(arrival_seed)]
    return (*cmd, "--lead-in", str(int(seconds)))


def _run_lead_in(
    scenario: ScenarioDef,
    *,
    seconds: float,
    runner: CommandRunner,
    arrival_seed: int | None,
    mqtt_target: str | None,
    wrap: Callable[[Sequence[str]], Sequence[str]],
    clock_fn: Callable[[], float],
    settle: Callable[[float], tuple[bool, str]] | None = None,
    settle_max_seconds: float = 0.0,
    settle_chunk_seconds: float = 60.0,
) -> dict[str, Any] | None:
    """Run the lead-in to completion; ``None`` when none was asked for or the
    scenario has nothing to feed the collector.

    With ``settle`` (deviation 4, 25/10/2026), publishing continues past
    ``seconds`` in ``settle_chunk_seconds`` chunks until ``settle(now)``
    reports the twin workloads' desired replicas steady, or until
    ``settle_max_seconds`` in total. A run that never settles still runs; the
    record says so, and the reaction metric's own quiescence rule decides.
    """
    if seconds <= 0 or not scenario.generator.get("queue"):
        return None
    command = build_lead_in_command(scenario, seconds=seconds, arrival_seed=arrival_seed, mqtt_target=mqtt_target)
    if isinstance(command, str):
        return {"requested_seconds": float(seconds), "applied": False, "reason": command}
    started = clock_fn()
    result = runner.run(list(wrap(command)), timeout=seconds + 60.0)
    settle_report: dict[str, Any] | None = None
    if settle is not None and result.returncode == 0:
        chunk = build_lead_in_command(
            scenario, seconds=settle_chunk_seconds, arrival_seed=arrival_seed, mqtt_target=mqtt_target,
        )
        checks = 0
        settled, detail = settle(clock_fn())
        checks += 1
        while not settled and clock_fn() - started + settle_chunk_seconds <= settle_max_seconds:
            result = runner.run(list(wrap(chunk)), timeout=settle_chunk_seconds + 60.0)
            if result.returncode != 0:
                break
            settled, detail = settle(clock_fn())
            checks += 1
        settle_report = {"settled": settled, "detail": detail, "checks": checks,
                         "max_seconds": float(settle_max_seconds)}
    ended = clock_fn()
    lead_in = {
        "requested_seconds": float(seconds),
        "applied": result.returncode == 0,
        "exit_code": result.returncode,
        "started_epoch_seconds": started,
        "ended_epoch_seconds": ended,
        "elapsed_seconds": ended - started,
        "stderr_tail": result.stderr.strip()[-500:],
        "reason": "published at the scenario's starting rate for one collector window before the measured run",
    }
    if settle_report is not None:
        lead_in["settle"] = settle_report
    return lead_in


# Deviation 4: worst case is a scale-up at the lead-in's start, held for the
# 5 m scale-down-delay plus one 60 s settle span; 900 s leaves room for that
# and for a backlog the queue gate could not clear.
DEFAULT_LEAD_IN_MAX_SECONDS = 900.0


def _replica_settle_check(
    http: HttpClient, config: CollectionConfig, *, settle_seconds: float,
) -> Callable[[float], tuple[bool, str]]:
    """``settle(now)`` for :func:`_run_lead_in`, on the reaction metric's own
    observable (:func:`campaign2.desired_replicas_query`)."""
    step_seconds = float(str(config.step).rstrip("s"))
    query = campaign2.desired_replicas_query(config.namespace, tuple(sorted(config.odte_targets)))

    def settle(now: float) -> tuple[bool, str]:
        try:
            result = collect.query_range(http, query, now - settle_seconds - step_seconds, now, step=config.step)
        except (HttpError, ValueError) as exc:
            return False, f"Prometheus query failed ({exc})"
        points = sorted(pt for _labels, series in result.series for pt in series)
        return campaign2.replicas_settled(points, now=now, settle_seconds=settle_seconds, step_seconds=step_seconds)

    return settle


def _start_injection(
    plan: inject.InjectionPlan | None,
    *,
    runner: CommandRunner,
    load_start_epoch: float,
    dry_run: bool,
    clock_fn: Callable[[], float],
    sleep_fn: Callable[[float], None],
) -> tuple[threading.Thread | None, list[inject.InjectionOutcome]]:
    """Fire the injection on its own thread, alongside the load.

    Returns the thread (to join once the load finishes) and a one-slot list
    the thread writes its outcome into. A thread rather than a callback
    because the injector has to act *while* the generators are blocking --
    "300 s into the run" has no meaning otherwise.
    """
    sink: list[inject.InjectionOutcome] = []
    if plan is None:
        return None, sink

    def body() -> None:
        sink.append(
            inject.execute_injection(
                plan,
                runner=runner,
                clock=clock_fn,
                sleep=sleep_fn,
                load_start_epoch=load_start_epoch,
                dry_run=dry_run,
            )
        )

    thread = threading.Thread(target=body, name=f"injection-{plan.injector_id}", daemon=True)
    thread.start()
    return thread, sink


def _read_rapl_microjoules(config: CollectionConfig) -> float | None:
    """RAPL's cumulative package counter, in microjoules, or None.

    Read as a bracketing pair around the load (see run_one) because the
    counter is cumulative: a single reading is the machine's lifetime energy,
    not the run's. energy.read_rapl is still called separately for the run
    record's descriptive energy block; this is the pair the per-event figure
    needs.
    """
    reading = energy.read_rapl(_real_read_text, is_root=_is_root, path=config.rapl_path)
    # EnergyReading carries joules; until 26/09/2026 this read a `.value`
    # attribute that does not exist. The line is only reached as root on a
    # host with RAPL, so the first real campaign run crashed on it.
    if not reading.available or reading.joules is None:
        return None
    return reading.joules * 1_000_000.0


def _read_rapl_range_microjoules(config: CollectionConfig) -> float | None:
    """The counter's wrap point, ``max_energy_range_uj`` beside ``energy_uj``:
    the kernel's own figure, so a wrap is corrected without guessing its
    width (live.joules_per_event). None when it cannot be read."""
    if not _is_root():
        return None
    path = str(Path(config.rapl_path).with_name("max_energy_range_uj"))
    try:
        return float(_real_read_text(path).strip())
    except (OSError, ValueError, AttributeError):
        return None


def _twin_interface_modes(runner: CommandRunner, namespace: str) -> dict[str, Any]:
    """Each Twin Interface's requested and observed execution mode, for the
    record. Descriptive, not a fidelity check: the exclusion rule is
    unchanged. It exists because a hybrid arm's modes move during a run, and
    until 28/09/2026 no record said which mode any interface was in, so a
    run could not be reconstructed afterwards (bring-up-log, 27/09/2026)."""
    result = runner.run(["kubectl", "get", "twininterfaces", "-n", namespace, "-o", "json"], timeout=30)
    if result.returncode != 0:
        return {"available": False, "detail": result.stderr[-300:]}
    try:
        items = json.loads(result.stdout)["items"]
    except (ValueError, KeyError) as exc:
        return {"available": False, "detail": f"unparseable twininterfaces list: {exc}"}
    return {
        "available": True,
        "interfaces": {
            item["metadata"]["name"]: {
                "spec": item.get("spec", {}).get("executionMode"),
                "observed": item.get("status", {}).get("observedExecutionMode"),
            }
            for item in items
        },
    }


def _overlay_patch_path(system: SystemDef) -> str | None:
    """The arm's own Twin Interface patch file, from the run matrix.

    H3 counts how many per-twin replica decisions an operator had to make for
    this arm, and that is a property of the arm's overlay rather than of
    anything observable at runtime -- so it is read from the manifest the
    system definition itself names, not inferred.
    """
    for path in system.selects.get("manifests", []) or []:
        if str(path).endswith("twin-interfaces.yaml"):
            return str(path)
    return None


def _overlay_td_by_interface(system: SystemDef) -> dict[str, float]:
    """Each measured interface's T_d, from the arm's own collector config
    (``collector-config.json`` beside its Twin Interface patch).

    Campaign 4's loaded-interface share within T_d needs the T_d the
    collector's histogram has an exact bucket edge at (ADR-0005); reading it
    from the file the arm deploys keeps one source for that number. Empty
    when the arm names no overlay or the file is unreadable, which makes
    those metrics unavailable rather than guessed.
    """
    patch = _overlay_patch_path(system)
    if not patch:
        return {}
    text = _real_read_text(os.path.join(os.path.dirname(patch), "collector-config.json"))
    if text is None:
        return {}
    try:
        interfaces = json.loads(text).get("interfaces", {})
        return {name: float(spec["desired_timeliness_td"]) for name, spec in interfaces.items()
                if isinstance(spec, dict) and "desired_timeliness_td" in spec}
    except (json.JSONDecodeError, AttributeError, TypeError, ValueError):
        return {}


def _cpu_snapshot(config: CollectionConfig) -> dict[str, float | None]:
    """Cumulative CPU-seconds for the generator and cluster cpusets, read
    at one instant. Taken either side of the load so the fraction is a
    delta over a known window rather than a lifetime average."""
    return {
        "generator": live.read_cpuset_cpu_seconds(_real_read_text, cgroup_path=config.generator_cgroup_path),
        "sut": live.read_cgroup_set_cpu_seconds(_real_read_text, cgroup_paths=config.sut_cgroup_paths),
    }


def _host_boot_context() -> dict[str, Any]:
    boot_id = _real_read_text("/proc/sys/kernel/random/boot_id")
    uptime = _real_read_text("/proc/uptime")
    try:
        uptime_seconds = float(uptime.split()[0]) if uptime else None
    except ValueError:
        uptime_seconds = None
    return {"boot_id": boot_id.strip() if boot_id else None, "uptime_seconds": uptime_seconds}


def _resolve_sut_cgroups(config: CollectionConfig, runner: CommandRunner) -> CollectionConfig:
    """Fill in this run's SUT cgroups from the live k3d containers, unless
    the collection config names them explicitly. Resolved per run rather
    than once per campaign: a node container recreated mid-campaign gets a
    new docker-<id>.scope. A set that cannot be resolved, or that includes
    a cgroup with no process anywhere beneath it, is left empty, which
    makes ``sut_cpu_fraction`` unavailable rather than a reading of nothing."""
    paths = config.sut_cgroup_paths or live.resolve_k3d_node_cgroups(
        runner, _real_read_text, cluster=config.k3d_cluster
    ) or ()
    if not all(live.cgroup_is_populated(_real_read_text, cgroup_path=p) for p in paths):
        paths = ()
    return replace(config, sut_cgroup_paths=tuple(paths))


def run_one(
    planned: PlannedRun,
    *,
    system: SystemDef,
    scenario: ScenarioDef,
    runner: CommandRunner,
    dry_run: bool,
    window_seconds: float = DEFAULT_WINDOW_SECONDS,
    clock: Clock | None = None,
    preflight_report_only: bool | None = None,
    synthetic_overrides: Mapping[str, Any] | None = None,
    collection_config: CollectionConfig | None = None,
    prometheus: HttpClient | None = None,
    target_url: str = DEFAULT_TARGET_URL,
    mqtt_target: str | None = None,
    intervention_log_path: str | None = None,
    injectors: Mapping[str, Any] | None = None,
    sleep: Callable[[float], None] | None = None,
    pre_run_queue_gate: Mapping[str, Any] | None = None,
    pre_run_outage_pause: Mapping[str, Any] | None = None,
    lead_in_seconds: float | None = None,
    lead_in_settle_seconds: float = 0.0,
    lead_in_max_seconds: float = DEFAULT_LEAD_IN_MAX_SECONDS,
) -> RunOutcome:
    """Run (or, in dry-run, simulate) exactly one planned run.

    ``synthetic_overrides`` lets a caller (principally tests) force specific
    synthetic values -- e.g. a rate mismatch, non-zero dropped iterations,
    or a non-steady series -- without fighting the default RNG; unset keys
    keep their deterministic default. It has no effect when ``dry_run`` is
    False (a real run has no synthetic data to override).

    ``collection_config`` and ``prometheus`` only matter for a real run;
    both are injectable so the live path is testable with a
    ``FakeTransport`` and no cluster (:mod:`harness.live`).

    ``injectors`` is the registry a degradation scenario's
    ``degradation_injector.ref`` resolves against. A degradation scenario run
    without it **raises** rather than running undegraded: a run that quietly
    skipped its own degradation would pass every monitor and be
    indistinguishable from a valid one (ADR-0018).

    ``lead_in_seconds`` defaults to ``window_seconds``, the ODTE collector's
    window: that much steady publishing precedes the measured window
    (:func:`build_lead_in_command`). ``0`` turns it off, which reproduces
    campaign 1's behaviour. ``lead_in_settle_seconds`` (deviation 4) extends
    a real run's lead-in, up to ``lead_in_max_seconds``, until the twin
    workloads' desired replicas have held for that long; ``0`` keeps the
    fixed lead-in.
    """
    clock = clock or SystemClock()
    sleep = sleep or time.sleep
    report_only = dry_run if preflight_report_only is None else preflight_report_only
    config = collection_config or CollectionConfig()
    injection_plan = inject.build_injection_plan(scenario, injectors or {})

    # 1. Preflight (docs/evaluation.md 'Machine-state controls').
    preflight_ctx = PreflightContext(read_text=_real_read_text, runner=runner, is_root=_is_root, report_only=report_only)
    preflight_report = run_preflight(preflight_ctx)

    # 2. Start load: every external tool invocation goes through `runner`.
    # The host-state samples bracketing it are what turn cumulative cgroup
    # and sysfs counters into per-run deltas -- neither is meaningful as an
    # absolute reading.
    load_plan = build_load_plan(
        scenario, target_url=target_url, injection=injection_plan, arrival_seed=planned.seed,
        mqtt_target=mqtt_target,
    )
    if not dry_run:
        # Every generator runs inside the generator slice, which is both
        # what pins it to its own cores and what makes its CPU time
        # measurable (harness.live.generator_argv). Real runs only: a dry
        # run's recorded argv stays exactly what the scenario asked for.
        load_plan = LoadPlan(
            primary=tuple(tuple(live.generator_argv(c, slice_name=config.generator_slice)) for c in load_plan.primary),
            cross_check=tuple(
                tuple(live.generator_argv(c, slice_name=config.generator_slice)) for c in load_plan.cross_check
            ),
        )
        config = _resolve_sut_cgroups(config, runner)
    load_commands = load_plan.all_commands()
    settle = None
    if not dry_run and lead_in_settle_seconds:
        settle = _replica_settle_check(
            prometheus or HttpClient(base_url=config.prometheus_base_url, timeout=30.0),
            config, settle_seconds=lead_in_settle_seconds,
        )
    lead_in = _run_lead_in(
        scenario,
        seconds=window_seconds if lead_in_seconds is None else lead_in_seconds,
        runner=runner,
        arrival_seed=planned.seed,
        mqtt_target=mqtt_target,
        wrap=(lambda c: c) if dry_run else (lambda c: live.generator_argv(c, slice_name=config.generator_slice)),
        clock_fn=clock.now,
        settle=settle,
        settle_max_seconds=lead_in_max_seconds,
    )
    modes_before = None if dry_run else _twin_interface_modes(runner, config.namespace)
    throttle_before = None if dry_run else live.read_throttle_count(_real_read_text, root=config.cpu_sysfs_root)
    cpu_before = {} if dry_run else _cpu_snapshot(config)
    rapl_before = None if dry_run else _read_rapl_microjoules(config)
    # Campaign 4 (item 33): the Knative and KEDA scaling settings in force,
    # read immediately before the window opens.
    scaling_settings = None if dry_run else campaign4.read_scaling_settings(
        runner, namespace=config.namespace, interfaces=campaign2.TWIN_INTERFACES, now=clock.now(),
    )
    window_start = clock.now()
    injection_thread, injection_sink = _start_injection(
        injection_plan,
        runner=runner,
        load_start_epoch=window_start,
        dry_run=dry_run,
        clock_fn=clock.now,
        sleep_fn=sleep,
    )
    load_results = _run_concurrently(
        load_plan.primary, runner=runner, timeout=scenario.duration_seconds + 60.0
    )
    window_end = clock.now()
    throttle_after = None if dry_run else live.read_throttle_count(_real_read_text, root=config.cpu_sysfs_root)
    cpu_after = {} if dry_run else _cpu_snapshot(config)
    rapl_after = None if dry_run else _read_rapl_microjoules(config)
    modes_after = None if dry_run else _twin_interface_modes(runner, config.namespace)
    timed_injection = None
    if injection_thread is not None and injection_plan is not None:
        # Bounded: a netem recovery that hangs must not hang the campaign.
        injection_thread.join(timeout=180.0)
        if injection_sink:
            timed_injection = injection_sink[0]
        else:
            # Still running, 180 s after the load stopped. Reported as its own
            # failure rather than falling through to "no injector ran": the
            # injector DID run, it has not finished, and the impairment it
            # applied may still be in place -- which is a statement about the
            # machine's state that the next run needs to hear.
            timed_injection = inject.InjectionOutcome(
                plan=injection_plan,
                source="unavailable",
                detail=(
                    "the injection thread was still running 180s after the load stopped: the "
                    "injection did not complete, and any impairment it applied may still be in "
                    "place on this machine"
                ),
            )
    injection = inject.resolve_injection(
        injection_plan,
        timed_injection,
        [result.stdout for result in load_results],
        dry_run=dry_run,
        load_start_epoch=window_start,
    )
    # What this run asked the platform to react to: an injected degradation,
    # or a burst scenario's own step change in arrival rate. reaction_time is
    # measured against whichever it is (harness.inject.resolve_stimulus).
    stimulus = inject.resolve_stimulus(scenario, injection=injection, load_start_epoch=window_start)

    # The cross-check runs OUTSIDE the measurement window (see LoadPlan):
    # its own load would otherwise land inside every range query above.
    cross_check_results = _run_concurrently(
        load_plan.cross_check, runner=runner, timeout=scenario.duration_seconds + 60.0
    )

    # 3. Collect. A real run reads Prometheus, the load generators' own
    # summaries and the host's cgroup/sysfs counters (harness.live); a dry
    # run has no cluster to query, so data is synthesised instead,
    # explicitly and only in dry-run mode.
    live_data: LiveRunData | None = None
    if dry_run:
        data = _synthesize_run_data(planned, scenario, window_seconds=window_seconds)
        if synthetic_overrides:
            data.update(synthetic_overrides)
        git_sha = _SYNTHETIC_GIT_SHA
    else:
        http = prometheus or HttpClient(base_url=config.prometheus_base_url, timeout=30.0)
        live_data = live.collect_live_run_data(
            scenario=scenario,
            config=config,
            http=http,
            read_text=_real_read_text,
            load_stdout=[result.stdout for result in load_results],
            window_start=window_start,
            window_end=window_end,
            throttle_count_before=throttle_before,
            throttle_count_after=throttle_after,
            cpu_before=cpu_before,
            cpu_after=cpu_after,
            rapl_before=rapl_before,
            rapl_after=rapl_after,
            rapl_range=None if dry_run else _read_rapl_range_microjoules(config),
            runner=runner,
            overlay_patch_path=_overlay_patch_path(system),
            intervention_log_path=intervention_log_path,
            stimulus_onset_epoch=stimulus.epoch_seconds,
            stimulus_detail=stimulus.detail,
            reaction_horizon_seconds=scenario.reaction_horizon_seconds,
            td_by_interface=_overlay_td_by_interface(system),
            scaling_settings=scaling_settings,
        )
        data = live_data.data()
        git_sha = collect.get_git_sha(runner)

    trimmed_series = _discard_first_window(
        data["throughput_series"], duration_seconds=scenario.duration_seconds, window_seconds=window_seconds
    )

    # 4. Fidelity.
    fidelity_report = evaluate_fidelity(
        intended_rate_hz=data["intended_rate_hz"],
        achieved_rate_hz=data["achieved_rate_hz"],
        dropped_iterations=data["dropped_iterations"],
        # The ingress queue only (ADR-0023): a backlog in the system under
        # test's own queues is an outcome, and gating on it would exclude
        # exactly the runs in which an arm delivered badly.
        queue_depth_samples=data["ingress_queue_depth_samples"],
        max_queue_depth=data["max_queue_depth"],
        generator_cpu_fraction=data["generator_cpu_fraction"],
        sut_cpu_fraction=data["sut_cpu_fraction"],
        max_generator_cpu_fraction=data["max_generator_cpu_fraction"],
        throttle_event_count=data["throttle_event_count"],
        steady_state_series=trimmed_series,
        scenario_kind=scenario.kind,
        injection=injection,
        queue_achieved_rate_hz=data.get("queue_achieved_rate_hz"),
        check_queue_rate=bool(scenario.generator.get("http") and scenario.generator.get("queue") and scenario.kind != "degradation"),
        http_failed_rate=data.get("http_failed_rate"),
        check_http_failures=bool(scenario.generator.get("http")),
        lead_in=lead_in,
    )

    # 5. Energy (all readers degrade gracefully; nothing real to read here).
    energy_readings = {
        "wall_plug": energy.read_wall_plug_meter(lambda: None).__dict__,
        "rapl": energy.read_rapl(_real_read_text, is_root=_is_root).__dict__,
    }
    cpu_seconds = data["cpu_seconds"]
    events_processed = data["events_processed"]
    cpu_seconds_per_event = (
        energy.cpu_seconds_per_event(cpu_seconds, int(events_processed))
        if cpu_seconds is not None and events_processed is not None and events_processed > 0
        else None
    )

    environment_manifest = collect.read_environment_manifest(
        read_text=_real_read_text, runner=runner, image_digests=collect.get_image_digests(runner),
    )

    started_at = format_rfc3339(window_start)
    # `analysis.io`'s schema admits only numbers and non-empty lists of
    # numbers, so an input that was never measured is OMITTED rather than
    # written as a zero -- `RunRecord.metric_values` returns None for a
    # metric a run does not have, which is exactly the "this run cannot
    # contribute to that comparison" signal `report.py` needs. Writing 0.0
    # instead would silently drag every aggregate toward zero.
    candidate_metrics: dict[str, Any] = {
        "throughput": data["achieved_rate_hz"],
        "intended_rate_hz": data["intended_rate_hz"],
        "latency_p50": data["latency_p50_ms"],
        "latency_p90": data["latency_p90_ms"],
        "latency_p95": data["latency_p95_ms"],
        "latency_p99": data["latency_p99_ms"],
        "cpu_used": data["sut_cpu_fraction"],
        "cost_proxy": cpu_seconds,
        "cpu_seconds_per_event": cpu_seconds_per_event,
        "dropped_iterations": data["dropped_iterations"],
        "http_failed_rate": data.get("http_failed_rate"),
        "queue_depth_samples": list(data["queue_depth_samples"] or []),
        "ingress_queue_depth_samples": list(data["ingress_queue_depth_samples"] or []),
        "throughput_series": list(trimmed_series),
        "first_window_discarded_seconds": float(window_seconds),
        "generator_cpu_fraction": data["generator_cpu_fraction"],
        "sut_cpu_fraction": data["sut_cpu_fraction"],
        "throttle_event_count": data["throttle_event_count"],
        # The pre-registered metrics (docs/pre-registration.md). Each is
        # omitted rather than zeroed when unavailable, exactly as every other
        # metric is (ADR-0016), so a criterion on a metric nobody could
        # collect reports "insufficient data" rather than a verdict.
        "odte_ge_target_fraction": data.get("odte_ge_target_fraction"),
        "odte_ge_target_fraction_weakest": data.get("odte_ge_target_fraction_weakest"),
        "manual_tuning_actions": data.get("manual_tuning_actions"),
        "manual_interventions": data.get("manual_interventions"),
        "cold_start_to_serving_time": data.get("cold_start_to_serving_time"),
        "reaction_time": data.get("reaction_time"),
        "joules_per_event": data.get("joules_per_event"),
        # Campaign 2 (ADR-0029; docs/campaign-2-plan.md contracts): read from
        # the twins' completions, pods, queues and replicas. Units in names.
        "e2e_latency_ms_p50": data.get("e2e_latency_ms_p50"),
        "e2e_latency_ms_p95": data.get("e2e_latency_ms_p95"),
        "e2e_latency_ms_p99": data.get("e2e_latency_ms_p99"),
        "ingress_latency_ms_p95": data["latency_p95_ms"] if scenario.generator.get("http") else None,
        "processed_rate_hz": data.get("processed_rate_hz"),
        "completion_ratio": data.get("completion_ratio"),
        "twin_cpu_seconds": data.get("twin_cpu_seconds"),
        "twin_pod_cpu_seconds": data.get("twin_pod_cpu_seconds"),
        "twin_cpu_seconds_per_event": data.get("twin_cpu_seconds_per_event"),
        "node_cpu_seconds": data.get("node_cpu_seconds"),
        "odte_ge_target_fraction_weakest_instance": data.get("odte_ge_target_fraction_weakest_instance"),
        "reaction_time_s": data.get("reaction_time_s"),
        "reaction_censored": data.get("reaction_censored"),
        # Campaign 3 (ADR-0036): what the EAC did. Absent for an arm with no
        # EAC, never 0.
        "eac_switches_to_microservice": data.get("eac_switches_to_microservice"),
        "eac_switches_to_serverless": data.get("eac_switches_to_serverless"),
        "eac_microservice_seconds": data.get("eac_microservice_seconds"),
        "eac_actions": data.get("eac_actions"),
        # Campaign 4 (docs/campaign-4-findings.md; harness.campaign4). NEW
        # NAMES ONLY: every metric above keeps its campaign 2/3 definition,
        # and an improved definition sits beside it under its own name.
        **{name: data.get(name) for name in CAMPAIGN4_METRICS},
        # Names that depend on the scenario's loaded interfaces (ADR-0040):
        # absent from the fixed list above, so campaign 4's first launch
        # collected and then silently dropped them (deviation 6, 07/11/2026).
        **{name: data.get(name) for name in campaign4.secondary_loaded_metric_names(scenario.generator)},
    }
    metrics: dict[str, Any] = {
        name: value
        for name, value in candidate_metrics.items()
        if value is not None and value != []
    }
    omitted_metrics = sorted(set(candidate_metrics) - set(metrics))
    fidelity: dict[str, Any] = {
        "valid": fidelity_report.valid,
        "reasons": list(fidelity_report.reasons),
        "checks": [{"name": c.name, "passed": c.passed, "detail": c.detail} for c in fidelity_report.checks],
        "steady_state": {
            "reached": fidelity_report.steady_state.reached,
            "start_index": fidelity_report.steady_state.start_index,
            "warmup_samples": fidelity_report.steady_state.warmup_samples,
            "reason": fidelity_report.steady_state.reason,
        },
        "preflight": preflight_report.to_json(),
        "energy": energy_readings,
        "environment": {
            "kernel": environment_manifest.kernel,
            "cpu_model": environment_manifest.cpu_model,
            "governor": environment_manifest.governor,
            "turbo_disabled": environment_manifest.turbo_disabled,
            "component_versions": environment_manifest.component_versions,
            "image_digests": environment_manifest.image_digests,
        },
        "cell_id": planned.cell_id,
        "block_index": planned.block_index,
        "position_in_block": planned.position_in_block,
        "repetition_index": planned.repetition_index,
        "load_command_count": len(load_commands),
        "dropped_iterations_gate": "docs/evaluation.md: a run is valid only if dropped_iterations == 0",
        "omitted_metrics": omitted_metrics,
        # Present on EVERY run, not only degradation ones: "this scenario
        # injected nothing" is a fact about the run worth recording
        # explicitly, and its absence would otherwise be indistinguishable
        # from an injection this field was added too late to capture.
        "injection": injection.to_json() if injection else None,
        # The twin CPU budget the arm was applied under (ADR-0040), or None:
        # no budget, and apply.sh removed any quota. On every run, like
        # "injection", so its absence is never ambiguous.
        "cpu_budget": scenario.cpu_budget,
        "stimulus": {
            "epoch_seconds": stimulus.epoch_seconds,
            "source": stimulus.source,
            "detail": stimulus.detail,
        },
    }
    if dry_run:
        fidelity["synthetic"] = True
    else:
        # Provenance for every input of a real run: which source it came
        # from, the exact query or path, and which inputs were not
        # available at all. This is what makes a real record auditable
        # after the fact without re-running it.
        fidelity["collection"] = live_data.provenance() if live_data else {}
        if live_data and live_data.instance_series:
            fidelity["instance_series"] = live_data.instance_series
        if live_data and live_data.campaign2:
            fidelity["campaign2"] = live_data.campaign2
        if live_data and live_data.campaign4:
            fidelity["campaign4"] = live_data.campaign4
        fidelity["window"] = {
            "start_epoch_seconds": window_start,
            "end_epoch_seconds": window_end,
            "elapsed_seconds": window_end - window_start,
            "load_exit_codes": [result.returncode for result in load_results],
            # The generators' own stderr, tail only, so that a run whose load
            # failed says why. Until 26/09/2026 this was discarded: the first
            # real rehearsal run's publisher exited 1 after 12 s and the record
            # could only say that it had.
            "load_stderr_tail": [result.stderr[-2000:] for result in load_results],
            # Separate, because the cross-check deliberately runs after the
            # window closes: folding its exit code in with the primary
            # generators' would suggest it ran inside the measurement.
            "cross_check_exit_codes": [result.returncode for result in cross_check_results],
            # Kept for the same reason as load_stderr_tail: the first real wrk2
            # run exited 1 and the record could not say why (a build fault that
            # panicked wrk2's Lua bootstrap, 26/09/2026).
            "cross_check_stderr_tail": [result.stderr[-2000:] for result in cross_check_results],
        }
        if cross_check_results:
            result = cross_check_results[0]
            summary = collect.parse_wrk2_output(result.stdout)
            status = re.search(r"WRK2_STATUS_ERRORS:\s*(\d+)", result.stdout)
            sockets = re.search(r"WRK2_SOCKET_ERRORS:\s*(\d+)", result.stdout)
            fidelity["cross_check"] = {
                "tool": "wrk2", "requests": summary.requests,
                "duration_seconds": summary.duration_seconds,
                "latency_p50_ms": summary.latency_p50_ms,
                "latency_p99_ms": summary.latency_p99_ms,
                "http_status_errors": int(status.group(1)) if status else None,
                "socket_errors": int(sockets.group(1)) if sockets else None,
                "valid": (result.returncode == 0 and summary.requests > 0
                          and status is not None and int(status.group(1)) == 0
                          and sockets is not None and int(sockets.group(1)) == 0),
            }

    record = {
        "run_id": planned.run_id,
        "system": system.id,
        "scenario": scenario.id,
        "seed": planned.seed,
        "git_sha": git_sha,
        "started_at": started_at,
        "metrics": metrics,
        "fidelity": fidelity,
    }
    if modes_before is not None:
        record["fidelity"]["execution_modes"] = {"window_start": modes_before, "window_end": modes_after}
    if pre_run_queue_gate is not None:
        record["fidelity"]["pre_run_queue_gate"] = dict(pre_run_queue_gate)
    if lead_in is not None:
        record["fidelity"]["lead_in"] = lead_in
    if pre_run_outage_pause is not None:
        record["fidelity"]["pre_run_outage_pause"] = dict(pre_run_outage_pause)
    if not dry_run:
        # Which boot of the host this run ran in, and how long after it: with
        # power cuts and automatic recovery (experiments/campaign/), the
        # analysis can check whether runs soon after a reboot behave
        # differently. Descriptive only; it is not an exclusion rule.
        record["fidelity"]["host"] = _host_boot_context()
    return RunOutcome(record=record, fidelity_report=fidelity_report)


@dataclass(frozen=True)
class CampaignResult:
    campaign_id: str
    planned_run_ids: tuple[str, ...]
    completed_run_ids: tuple[str, ...]
    resumed_skipped_run_ids: tuple[str, ...]
    invalid_run_ids: tuple[str, ...]
    manifest_path: Path


def _atomic_write_json(path: Path, payload: Any) -> None:
    """Write ``path`` so that it either holds the whole payload or does not
    exist. Resume skips any run whose record file exists, so a record
    truncated by a power cut mid-write would otherwise be treated as done
    and silently lost from the campaign.

    The temporary name deliberately does not end in ``.json``:
    ``analysis.io`` globs ``*.json`` in the output directory, and a leftover
    temporary file is not a run record. fsync before the rename, then of the
    directory after it, so the rename cannot be persisted ahead of the data."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, indent=2))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    try:
        dir_fd = os.open(path.parent, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def write_campaign_status(out_dir: Path, state: str, **fields: Any) -> None:
    """``<out>/_campaign/status.json``: what the campaign is doing right now,
    for experiments/notify/ to read. Without it, hours spent waiting out a
    scheduled power cut, or in the post-boot readiness gate, would look like
    a stall. Best-effort: a status write must never stop a campaign."""
    try:
        _atomic_write_json(
            Path(out_dir) / "_campaign" / "status.json",
            {"state": state, "since_epoch": time.time(), **fields},
        )
    except OSError:
        pass


def _write_manifest(path: Path, payload: dict[str, Any]) -> None:
    _atomic_write_json(path, payload)


def _verify_cluster_target(runner: CommandRunner, expected_context: str) -> None:
    """Refuse a real campaign whose kubectl target is implicit or different."""
    kubeconfig = os.environ.get("KUBECONFIG")
    if not kubeconfig or not Path(kubeconfig).is_file():
        raise RuntimeError("real campaigns require KUBECONFIG pointing to an existing dedicated file")
    result = runner.run(["kubectl", "config", "current-context"], timeout=15.0)
    if result.returncode != 0 or result.stdout.strip() != expected_context:
        raise RuntimeError(
            f"kubectl context mismatch: expected {expected_context!r}, "
            f"observed {result.stdout.strip()!r} (exit {result.returncode})"
        )


def _verify_load_endpoints(
    scenarios: Sequence[ScenarioDef], target_url: str, mqtt_target: str | None = None
) -> None:
    """Catch unreachable load endpoints before a real campaign writes a run."""
    if any(s.generator.get("http") for s in scenarios):
        if target_url == DEFAULT_TARGET_URL:
            raise RuntimeError("host k6 requires --target-url with a host-reachable ingress address")
        parsed = urlparse(target_url)
        if not parsed.hostname:
            raise RuntimeError(f"invalid --target-url: {target_url!r}")
        host = "127.0.0.1" if parsed.hostname == "host.docker.internal" else parsed.hostname
        try:
            with socket.create_connection((host, parsed.port or (443 if parsed.scheme == "https" else 80)), timeout=3):
                pass
        except OSError as exc:
            raise RuntimeError(f"HTTP load target {target_url!r} is unreachable: {exc}") from exc
    if any((s.generator.get("queue") or {}).get("tool") in ("smart-city-mqtt", "mqtt-replay") for s in scenarios):
        host, port = parse_mqtt_target(mqtt_target or DEFAULT_MQTT_TARGET)
        try:
            with socket.create_connection((host, port), timeout=3):
                pass
        except OSError as exc:
            raise RuntimeError(
                f"MQTT publisher target {host}:{port} is unreachable (pass --mqtt-target with a NodePort "
                "address from ktwin-bringup/host-load-endpoints.yaml, or forward RabbitMQ to "
                f"{DEFAULT_MQTT_TARGET}): {exc}"
            ) from exc


# Secrets an arm needs that no manifest in this repository creates, keyed by
# the arm flag that needs them. KEDA's drain-time scaler speaks HTTP to the
# RabbitMQ management API, and no Secret the RabbitMQ Cluster Operator makes
# carries an HTTP-form URI (render/drain-time-scaledobject.yaml). Missing, it
# does not fail loudly where it matters: KEDA leaves every ScaledObject
# un-Ready, and the harness only notices when the arm fails to reconcile,
# after the campaign has already run every earlier arm. Found 27/09/2026:
# the smoke campaign retried that failure every 10 minutes for 7 hours.
ARM_PREREQUISITE_SECRETS: dict[tuple[str, str], tuple[str, str]] = {
    ("keda_scaling_mode", "ExpectedQueueConsumptionTime"): ("ktwin-rabbitmq-management-conn-http", "host"),
}


def _verify_arm_prerequisites(systems: Sequence[SystemDef], runner: CommandRunner, namespace: str) -> None:
    """Refuse to start a campaign whose plan includes an arm whose
    out-of-band prerequisites are absent, before any run is written."""
    missing: list[str] = []
    for (flag, value), (secret, key) in ARM_PREREQUISITE_SECRETS.items():
        arms = sorted({s.id for s in systems if (s.selects.get("flags") or {}).get(flag) == value})
        if not arms:
            continue
        result = runner.run(
            ["kubectl", "-n", namespace, "get", "secret", secret, "-o", f"jsonpath={{.data.{key}}}"], timeout=30
        )
        if result.returncode != 0 or not result.stdout.strip():
            missing.append(f"Secret {namespace}/{secret} (key {key!r}), needed by {', '.join(arms)}")
    if missing:
        raise RuntimeError(
            "arm prerequisites missing; provision them as docs/reproduction.md describes: " + "; ".join(missing)
        )


DEFAULT_DRAIN_TIMEOUT_SECONDS = 600.0


def _list_queue_backlog(runner: CommandRunner, namespace: str) -> dict[str, tuple[int, int]]:
    """Every queue in the vhost, as ``{name: (ready, unacknowledged)}``."""
    result = runner.run([
        "kubectl", "-n", namespace, "exec", "rabbitmq-server-0", "-c", "rabbitmq", "--",
        "rabbitmqctl", "list_queues", "--quiet", "--no-table-headers",
        "name", "messages_ready", "messages_unacknowledged",
    ], timeout=75.0)
    if result.returncode != 0:
        raise RuntimeError(f"cannot list RabbitMQ queues: {result.stderr[-800:]}")
    backlog: dict[str, tuple[int, int]] = {}
    for line in result.stdout.splitlines():
        fields = line.split("\t")
        if len(fields) != 3:
            continue
        try:
            backlog[fields[0]] = (int(fields[1]), int(fields[2]))
        except ValueError:
            continue
    return backlog


def _drain_queues_before_run(
    runner: CommandRunner,
    namespace: str,
    *,
    timeout_seconds: float = DEFAULT_DRAIN_TIMEOUT_SECONDS,
    poll_seconds: float = 15.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Make sure a run never starts on the previous run's backlog (ADR-0023).

    Found in the first Linux rehearsal (26/09/2026): steady-ramp left ~8,000
    messages in the off-street-parking queue, which drains at a few per
    second through a parallelism-1 Trigger, and the next run -- a different
    arm -- started on top of it. One arm's leftover load would have been
    measured as another's.

    Waits up to ``timeout_seconds`` for every queue to hold nothing ready or
    unacknowledged, then purges whatever is still ready. Unacknowledged
    messages cannot be purged (a consumer holds them); they are recorded.
    Everything this did goes into the next run's record, so a purge is never
    silent. Between runs is outside every measurement window.
    """
    started = clock()
    initial = _list_queue_backlog(runner, namespace)
    backlog = initial
    while any(ready or unacked for ready, unacked in backlog.values()) and clock() - started < timeout_seconds:
        sleep(poll_seconds)
        backlog = _list_queue_backlog(runner, namespace)
    waited = clock() - started
    purged: dict[str, int] = {}
    for name, (ready, _unacked) in sorted(backlog.items()):
        if ready:
            result = runner.run([
                "kubectl", "-n", namespace, "exec", "rabbitmq-server-0", "-c", "rabbitmq", "--",
                "rabbitmqctl", "purge_queue", name,
            ], timeout=75.0)
            if result.returncode != 0:
                raise RuntimeError(f"cannot purge queue {name!r} before the run: {result.stderr[-800:]}")
            purged[name] = ready
    return {
        "initial_backlog": {name: {"ready": r, "unacknowledged": u} for name, (r, u) in sorted(initial.items()) if r or u},
        "waited_seconds": round(waited, 1),
        "timeout_seconds": timeout_seconds,
        "purged_ready_messages": purged,
        "unacknowledged_at_start": {name: u for name, (_r, u) in sorted(backlog.items()) if u},
    }


def _verify_mqtt_ingress(runner: CommandRunner, namespace: str) -> None:
    """Refuse load when the MQTT bridge queue has no consumer or old backlog."""
    result = runner.run([
        "kubectl", "-n", namespace, "exec", "rabbitmq-server-0", "-c", "rabbitmq", "--",
        "rabbitmqctl", "list_queues", "name", "messages_ready",
        "messages_unacknowledged", "consumers",
    ], timeout=75.0)
    if result.returncode != 0:
        raise RuntimeError(f"cannot inspect RabbitMQ MQTT ingress queue: {result.stderr[-800:]}")
    for line in result.stdout.splitlines():
        fields = line.split("\t")
        if len(fields) == 4 and fields[0] == "mqtt-dispatcher-queue":
            try:
                ready, unacknowledged, consumers = map(int, fields[1:])
            except ValueError as exc:
                raise RuntimeError(f"invalid MQTT ingress queue counters: {line!r}") from exc
            if ready or unacknowledged or consumers < 1:
                raise RuntimeError(
                    "MQTT ingress queue is not ready: "
                    f"ready={ready}, unacknowledged={unacknowledged}, consumers={consumers}"
                )
            return
    raise RuntimeError("MQTT ingress queue is absent from RabbitMQ list_queues")


def _drain_then_apply_arm(
    system: SystemDef, runner: CommandRunner, namespace: str, *, timeout_seconds: float,
    cpu_budget: str | None = None,
) -> dict[str, Any]:
    """Drain under the previous arm, then switch (deviation 4, 25/10/2026).

    Switching first let the next arm's own serverless form take the previous
    arm's backlog: `under-provisioned` left ~7,000 parking spot messages, the
    next run's revision woke at 20 replicas to clear them, and Knative held
    that through the next run's quiescence window. The gate also saw an empty
    broker and recorded no backlog at all.
    """
    gate = _drain_queues_before_run(runner, namespace, timeout_seconds=timeout_seconds)
    _apply_system_arm(system, runner, cpu_budget=cpu_budget)
    return gate


def _apply_system_arm(system: SystemDef, runner: CommandRunner, *, cpu_budget: str | None = None) -> None:
    """Reset the selected arm between runs before naming it in a record.

    ``cpu_budget`` (the scenario's, ADR-0040 Decision 4) becomes apply.sh's
    ``--cpu-budget``; without one nothing is passed, and apply.sh removes any
    budget a previous scenario left, so a budget never leaks across runs."""
    script = Path(__file__).resolve().parents[2] / "src/manifests/overlays/apply.sh"
    argv = ["bash", str(script), system.id]
    if cpu_budget is not None:
        argv += ["--cpu-budget", cpu_budget]
    result = runner.run(argv, timeout=600.0)
    if result.returncode != 0:
        raise RuntimeError(
            f"failed to apply system arm {system.id!r} (exit {result.returncode}): "
            f"{result.stderr[-800:]}"
        )
    if isinstance(runner, SubprocessRunner):
        _wait_system_arm(system, runner, script.parent)


ARM_RECONCILE_SECONDS = 900.0
CUTOVER_RETRIES_PER_ARM = 3


def _clear_cutover_failure(name: str, item: Mapping[str, Any], runner: CommandRunner,
                           retried: dict[str, int]) -> bool:
    """Let the operator retry a switch it gave up on (deviation 6, 07/11/2026).

    Operator patch 0009 does not retry a timed-out cutover while the spec
    asks for the same mode at the same generation. An arm's overlay is
    re-applied as a merge patch, so an unchanged spec never bumps the
    generation, and a switch that timed out because the previous arm's pods
    still held the shared CPU budget stayed on the old form for good: campaign
    4's restart failed this wait twice for exactly that. Before the measured
    window, clearing the marker (a status-subresource write, so no generation
    change and not a manual intervention) makes the operator try again. At
    most :data:`CUTOVER_RETRIES_PER_ARM` times per interface per arm switch."""
    status = item.get("status") or {}
    mode = (item.get("spec") or {}).get("executionMode")
    if not mode or status.get("cutoverFailedMode") != mode:
        return False
    if retried.get(name, 0) >= CUTOVER_RETRIES_PER_ARM:
        return False
    retried[name] = retried.get(name, 0) + 1
    patch = json.dumps({"status": {"cutoverFailedMode": None, "cutoverFailedGeneration": None}})
    done = runner.run(["kubectl", "patch", "twininterface", name, "-n", "ktwin", "--subresource=status",
                       "--type=merge", "-p", patch], timeout=30)
    print(f"arm switch: {name} cutover to {mode} had timed out; marker cleared for a retry "
          f"({retried[name]}/{CUTOVER_RETRIES_PER_ARM}, exit {done.returncode})", file=sys.stderr, flush=True)
    return done.returncode == 0


def _wait_system_arm(system: SystemDef, runner: CommandRunner, overlays_dir: Path) -> None:
    expected_path = overlays_dir / system.id / "twin-interfaces.yaml"
    expected = {
        item["metadata"]["name"]: item["spec"]
        for item in yaml.safe_load_all(expected_path.read_text()) if item
    }
    # 900 s, not 180 s (deviation 6, 07/11/2026): under the shared CPU budget
    # a switch can wait for the previous arm's pods to release their
    # requests, and the operator's own cutover timeout is 300 s.
    deadline = time.monotonic() + ARM_RECONCILE_SECONDS
    last = "no status read"
    settled_modes: dict[str, str] = {}
    retried: dict[str, int] = {}
    while time.monotonic() < deadline:
        status = runner.run(["kubectl", "get", "twininterfaces", "-n", "ktwin", "-o", "json"], timeout=30)
        if status.returncode == 0:
            observed = {item["metadata"]["name"]: item for item in json.loads(status.stdout)["items"]}
            pending = []
            settled_modes = {}
            for name, spec in expected.items():
                actual = observed.get(name, {})
                current = actual.get("spec", {})
                mode = current.get("executionMode")
                dynamic_mode = system.id in {"ours-rule", "ours-predictive"}
                if (
                    (not dynamic_mode and mode != spec["executionMode"])
                    or actual.get("status", {}).get("observedExecutionMode") != mode
                    or current.get("scalingPolicy") != spec["scalingPolicy"]
                    or current.get("service", {}).get("autoScaling", {}).get("minScale") != spec["service"]["autoScaling"]["minScale"]
                    or current.get("service", {}).get("autoScaling", {}).get("maxScale") != spec["service"]["autoScaling"]["maxScale"]
                ):
                    pending.append(name)
                    _clear_cutover_failure(name, actual, runner, retried)
                else:
                    settled_modes[name] = mode
            if not pending:
                break
            last = f"pending TwinInterfaces: {', '.join(pending)}"
        else:
            last = status.stderr[-500:]
        time.sleep(3)
    else:
        raise RuntimeError(f"arm {system.id!r} did not reconcile before load: {last}")
    for name, spec in expected.items():
        mode = settled_modes[name]
        resource = f"deployment/{name}" if mode == "microservice" else f"ksvc/{name}"
        # 600 s, not 120 s (07/11/2026): under the shared CPU budget
        # (ADR-0040) the new form's pods can only start once the old form
        # releases its requests, after the operator's drain grace period.
        argv = (["kubectl", "rollout", "status", resource, "-n", "ktwin", "--timeout=600s"]
                if mode == "microservice" else
                ["kubectl", "wait", resource, "-n", "ktwin", "--for=condition=Ready", "--timeout=600s"])
        ready = runner.run(argv, timeout=610)
        if ready.returncode != 0:
            raise RuntimeError(f"arm {system.id!r} resource {resource} not ready: {ready.stderr[-500:]}")
    _wait_previous_forms_gone(settled_modes, runner)


def _leftover_forms(modes: Mapping[str, str], names: set[str]) -> list[str]:
    """The workload objects of the form each Twin Interface is NOT in:
    a serverless twin's microservice Deployment ``<name>`` or ScaledObject
    ``<name>-scaledobject``, a microservice twin's Knative Service ``<name>``.
    ``names`` holds ``kind/name`` strings as ``kubectl get -o name`` prints
    them (lower-case kind, API group dropped by the caller)."""
    leftover: list[str] = []
    for twin, mode in sorted(modes.items()):
        if mode == "serverless":
            leftover += [n for n in (f"deployment/{twin}", f"scaledobject/{twin}-scaledobject") if n in names]
        elif mode == "microservice" and f"service/{twin}" in names:
            leftover.append(f"ksvc/{twin}")
    return leftover


def _wait_previous_forms_gone(modes: Mapping[str, str], runner: CommandRunner,
                              timeout_seconds: float = 600.0) -> None:
    """Wait until the form a twin switched away from is removed (07/11/2026).

    After a mode switch the operator keeps the old form through its dual-run
    grace period before draining it. Found in the first campaign 4 reference
    pilot: after the calibration's microservice arms, the old Deployments
    (one scaled to 20 by KEDA on the calibration's backlog) still held the
    shared CPU budget (ADR-0040) when the next run's lead-in began, so the
    run started with part of its budget taken by the previous arm. Every
    run now starts only once each twin runs in one form."""
    deadline = time.monotonic() + timeout_seconds
    last: list[str] = []
    while time.monotonic() < deadline:
        names: set[str] = set()
        ok = True
        for kind in ("deployments", "scaledobjects.keda.sh", "services.serving.knative.dev"):
            got = runner.run(["kubectl", "get", kind, "-n", "ktwin", "-o", "name"], timeout=30)
            if got.returncode != 0:
                ok = False
                break
            for line in got.stdout.split():
                kind_part, _, name = line.partition("/")
                names.add(f"{kind_part.split('.')[0]}/{name}")
        if ok:
            last = _leftover_forms(modes, names)
            if not last:
                return
        time.sleep(5)
    raise RuntimeError(f"previous execution forms not drained within {timeout_seconds:.0f}s: {', '.join(last)}")


def _verify_workload_inventory(workload_id: str, runner: CommandRunner) -> None:
    """Require the exact declared Twin Instance graph before a real run."""
    if workload_id not in {"smart-city-1n", "smart-city-5n"}:
        return
    inventory_path = Path(__file__).resolve().parents[1] / "scenarios" / f"{workload_id}-instances.json"
    expected = json.loads(inventory_path.read_text(encoding="utf-8"))["items"]
    result = runner.run(["kubectl", "get", "twininstances.dtd.ktwin", "-n", "ktwin", "-o", "json"], timeout=30.0)
    if result.returncode != 0:
        raise RuntimeError(f"cannot read {workload_id} Twin Instance inventory: {result.stderr[-800:]}")
    observed = json.loads(result.stdout)["items"]

    def signature(items: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
        return {
            item["metadata"]["name"]: (
                item["spec"]["interface"],
                json.dumps(item["spec"].get("twinInstanceRelationships") or [], sort_keys=True),
            )
            for item in items
        }

    if len(observed) != len(expected) or signature(observed) != signature(expected):
        raise RuntimeError(
            f"{workload_id} inventory differs from {inventory_path.name}: "
            f"expected {len(expected)} exact instances, observed {len(observed)}"
        )


def run_campaign(
    bundle: MatrixBundle,
    *,
    seed: int,
    out_dir: str | Path,
    dry_run: bool,
    runner: CommandRunner | None = None,
    only_cell: str | None = None,
    include_contingent_systems: bool = False,
    include_contingent_scenarios: bool = False,
    resume: bool = True,
    window_seconds: float = DEFAULT_WINDOW_SECONDS,
    campaign_id: str | None = None,
    clock: Clock | None = None,
    collection_config: CollectionConfig | None = None,
    prometheus: HttpClient | None = None,
    target_url: str = DEFAULT_TARGET_URL,
    mqtt_target: str | None = None,
    expected_context: str | None = None,
    drain_timeout_seconds: float = DEFAULT_DRAIN_TIMEOUT_SECONDS,
    outage_schedule_path: Path | None = None,
    minimum_per_cell: int | None = None,
    lead_in_seconds: float | None = None,
    lead_in_settle_seconds: float = 0.0,
    lead_in_max_seconds: float = DEFAULT_LEAD_IN_MAX_SECONDS,
) -> CampaignResult:
    """Walk the expanded matrix plan, writing one run record per run.

    Resume: a run whose record file already exists at ``<out_dir>/<run_id>.json``
    is skipped (its outcome is assumed unchanged) -- rerunning the same
    ``--matrix``/``--seed``/``--out`` is therefore safe and idempotent.
    """
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    runner = runner or (DryRunRunner() if dry_run else SubprocessRunner())
    clock = clock or SystemClock()
    if not dry_run:
        if not expected_context:
            raise RuntimeError("real campaigns require an explicit expected_context")
        _verify_cluster_target(runner, expected_context)

    planned_runs = expand_plan(
        bundle,
        seed=seed,
        include_contingent_systems=include_contingent_systems,
        include_contingent_scenarios=include_contingent_scenarios,
        minimum_override=minimum_per_cell,
        only_cell=only_cell,
    )
    if not dry_run and isinstance(runner, SubprocessRunner):
        _verify_load_endpoints([bundle.scenarios[run.scenario] for run in planned_runs], target_url, mqtt_target)
        _verify_arm_prerequisites(
            [bundle.systems[run.system] for run in planned_runs],
            runner,
            (collection_config or CollectionConfig()).namespace,
        )
    resolved_campaign_id = campaign_id or f"campaign-seed{seed}"
    manifest_path = out_path / "_campaign" / f"{resolved_campaign_id}-manifest.json"

    completed: list[str] = []
    resumed_skipped: list[str] = []
    invalid: list[str] = []
    verified_workloads: set[str] = set()

    for planned in planned_runs:
        record_path = out_path / f"{planned.run_id}.json"
        if resume and record_path.exists():
            resumed_skipped.append(planned.run_id)
            continue
        system = bundle.systems[planned.system]
        scenario = bundle.scenarios[planned.scenario]
        queue_gate: dict[str, Any] | None = None
        outage_pause: dict[str, Any] | None = None
        if not dry_run and outage_schedule_path is not None:
            # Before the arm is applied: a run that cannot finish before the
            # next announced power cut is not started (harness.outages). The
            # cluster idles through the wait, so a cut finds no run mid-write.
            outage_pause = outages.wait_for_safe_window(
                outage_schedule_path,
                needed_seconds=outages.estimate_run_seconds(
                    scenario.duration_seconds, has_http=bool(scenario.generator.get("http")),
                    drain_timeout_seconds=drain_timeout_seconds,
                    lead_in_seconds=lead_in_max_seconds if lead_in_settle_seconds else (
                        window_seconds if lead_in_seconds is None else lead_in_seconds),
                ),
                sleep=time.sleep,
                on_pause=lambda outage, until: (
                    print(
                        f"pausing before {planned.run_id}: scheduled power cut {outage.describe()}; "
                        f"resuming no earlier than {until:%d/%m/%Y %H:%M %Z}",
                        file=sys.stderr, flush=True,
                    ),
                    write_campaign_status(
                        out_path, "paused_for_outage", outage=outage.describe(),
                        resume_after=until.strftime("%d/%m/%Y %H:%M %Z"), next_run=planned.run_id,
                    ),
                ),
            )
        if not dry_run:
            write_campaign_status(out_path, "running", run_id=planned.run_id)
        if not dry_run:
            workload = bundle.workloads.get(scenario.workload)
            if workload is not None and not workload.campaign_ready:
                raise RuntimeError(
                    f"workload {workload.id!r} is not campaign-ready; resolve the inventory and cadence gates "
                    "in docs/workload-audit.md before real runs"
                )
            if workload is not None and workload.id not in verified_workloads:
                _verify_workload_inventory(workload.id, runner)
                verified_workloads.add(workload.id)
            namespace = (collection_config or CollectionConfig()).namespace
            if isinstance(runner, SubprocessRunner):
                queue_gate = _drain_then_apply_arm(
                    system, runner, namespace, timeout_seconds=drain_timeout_seconds,
                    cpu_budget=scenario.cpu_budget,
                )
            else:
                _apply_system_arm(system, runner, cpu_budget=scenario.cpu_budget)
            if isinstance(runner, SubprocessRunner) and scenario.generator.get("queue"):
                _verify_mqtt_ingress(runner, namespace)
        outcome = run_one(
            planned, system=system, scenario=scenario, runner=runner, dry_run=dry_run,
            window_seconds=window_seconds, clock=clock,
            collection_config=collection_config, prometheus=prometheus, target_url=target_url,
            mqtt_target=mqtt_target,
            # Every run gets an intervention log path, whether or not a file
            # appears there. That is what makes a zero a real observation
            # rather than a fabricated one: the channel existed, the operator
            # could have recorded an action, and none was recorded. Without a
            # configured path the metric is correctly unavailable, because
            # then nobody COULD have recorded one (harness.live.manual_interventions).
            #
            # The suffix is deliberately not `.json`: analysis.io globs
            # `*.json` in this directory, and an intervention log is not a
            # run record.
            intervention_log_path=str(out_path / f"{planned.run_id}.interventions"),
            injectors=bundle.injectors,
            pre_run_queue_gate=queue_gate,
            pre_run_outage_pause=outage_pause,
            lead_in_seconds=lead_in_seconds,
            lead_in_settle_seconds=lead_in_settle_seconds,
            lead_in_max_seconds=lead_in_max_seconds,
        )
        _atomic_write_json(record_path, outcome.record)
        completed.append(planned.run_id)
        if not outcome.fidelity_report.valid:
            invalid.append(planned.run_id)

        _write_manifest(
            manifest_path,
            {
                "campaign_id": resolved_campaign_id,
                "seed": seed,
                "dry_run": dry_run,
                "only_cell": only_cell,
                "planned_run_ids": [r.run_id for r in planned_runs],
                "completed_run_ids": completed,
                "resumed_skipped_run_ids": resumed_skipped,
                "invalid_run_ids": invalid,
                "updated_at": format_rfc3339(clock.now()),
            },
        )

    return CampaignResult(
        campaign_id=resolved_campaign_id,
        planned_run_ids=tuple(r.run_id for r in planned_runs),
        completed_run_ids=tuple(completed),
        resumed_skipped_run_ids=tuple(resumed_skipped),
        invalid_run_ids=tuple(invalid),
        manifest_path=manifest_path,
    )


_SYNTHETIC_BANNER = (
    "=" * 78 + "\n"
    "SYNTHETIC DATA -- this is a --dry-run: no cluster was contacted, no load\n"
    "was generated, and every metric below was fabricated by a seeded RNG for\n"
    "pipeline-shape testing only. Every record is marked fidelity.synthetic=true.\n"
    "Real-cluster functional rehearsals are separate and are not campaign data.\n" + "=" * 78
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="harness.run",
        description="Expand the run matrix and execute (or, in --dry-run, simulate) the campaign.",
    )
    parser.add_argument("--matrix", required=True, help="path to run-matrix.json")
    parser.add_argument("--systems", default=None, help="path to systems.json (default: alongside --matrix)")
    parser.add_argument("--scenarios", default=None, help="path to scenarios.json (default: alongside --matrix)")
    parser.add_argument(
        "--scenarios-dir", default=None,
        help="path to the experiments/scenarios/ workload directory (default: derived from --matrix)",
    )
    parser.add_argument("--injectors", default=None, help="path to degradation-injectors.json")
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--dry-run", action="store_true", help="simulate the campaign; no real cluster is touched")
    parser.add_argument(
        "--only", dest="only_cell", default=None,
        help="restrict the plan to one cell id, or several comma-separated",
    )
    parser.add_argument(
        "--lead-in-seconds", type=float, default=None,
        help="steady publishing before each measured window so the ODTE collector's window is full "
             "(default: the collector window, 300 s; 0 reproduces campaign 1)",
    )
    parser.add_argument(
        "--lead-in-settle-seconds", type=float, default=0.0,
        help="deviation 4: extend the lead-in until the twin workloads' desired replicas have held this "
             "long (0, the default, keeps the fixed lead-in)",
    )
    parser.add_argument(
        "--lead-in-max-seconds", type=float, default=DEFAULT_LEAD_IN_MAX_SECONDS,
        help="upper bound on a settling lead-in, start to end",
    )
    parser.add_argument(
        "--minimum-per-cell", type=int, default=None,
        help="expand blocks until every arm reaches this many repetitions instead of the matrix's minimum "
             "(adaptive rounds, ADR-0027); earlier blocks, their order and seeds are unchanged",
    )
    parser.add_argument(
        "--campaign-id", default=None,
        help="manifest name under <out>/_campaign (default campaign-seed<SEED>); an adaptive round uses its "
             "own so the base campaign's manifest is never overwritten",
    )
    parser.add_argument("--out", default="experiments/runs")
    parser.add_argument("--include-contingent-systems", action="store_true")
    parser.add_argument("--include-contingent-scenarios", action="store_true")
    parser.add_argument("--no-resume", action="store_true", help="rerun even runs with an existing record file")
    parser.add_argument(
        "--collection-config", default=None,
        help="path to a JSON collection config (Prometheus address, namespace, cpuset paths, PromQL "
             "overrides). Only read for a real run; see harness/live.py's CollectionConfig.",
    )
    parser.add_argument(
        "--target-url", default=DEFAULT_TARGET_URL,
        help="HTTP entry point the load generators are pointed at (real runs)",
    )
    parser.add_argument(
        "--mqtt-target", default=None,
        help=f"host:port the MQTT publishers connect to (real runs; default {DEFAULT_MQTT_TARGET}, a port-forward). "
             "Pass a NodePort address from ktwin-bringup/host-load-endpoints.yaml to keep kubectl port-forward "
             "out of the load path.",
    )
    parser.add_argument(
        "--drain-timeout", type=float, default=DEFAULT_DRAIN_TIMEOUT_SECONDS,
        help="seconds to wait before each real run for every RabbitMQ queue to drain; whatever is still "
             "ready is then purged and recorded in the run's record (ADR-0023)",
    )
    parser.add_argument(
        "--outage-schedule", default=None,
        help="file of announced power cuts (harness/outages.py format); before each real run the harness "
             "waits rather than start a run that cannot finish before the next one",
    )
    parser.add_argument("--kubeconfig", default=None, help="dedicated kubeconfig file (required for real runs)")
    parser.add_argument("--context", default=None, help="expected kubectl context (required for real runs)")
    args = parser.parse_args(argv)

    matrix_path = Path(args.matrix)
    systems_path = Path(args.systems) if args.systems else matrix_path.parent / "systems.json"
    scenarios_path = Path(args.scenarios) if args.scenarios else matrix_path.parent / "scenarios.json"
    scenarios_dir = Path(args.scenarios_dir) if args.scenarios_dir else matrix_path.parent.parent / "scenarios"
    injectors_path = Path(args.injectors) if args.injectors else scenarios_dir / "degradation-injectors.json"

    if not injectors_path.exists():
        # Refused rather than degraded: without the registry, every
        # degradation scenario in the plan would run as an ordinary load
        # scenario under a degradation scenario's name, and nothing
        # downstream could tell (ADR-0018).
        print(
            f"error: no degradation-injector registry at {injectors_path}. Pass --injectors, or "
            f"the campaign's degradation scenarios would run with nothing degraded.",
            file=sys.stderr,
        )
        return 2

    bundle = load_bundle(
        systems_path=systems_path,
        scenarios_path=scenarios_path,
        run_matrix_path=matrix_path,
        scenarios_dir=scenarios_dir if scenarios_dir.exists() else None,
        injectors_path=injectors_path,
    )

    collection_config = (
        CollectionConfig.from_json_file(args.collection_config, read_text=_real_read_text)
        if args.collection_config
        else CollectionConfig()
    )

    if not args.dry_run:
        if not args.kubeconfig or not args.context:
            parser.error("real runs require both --kubeconfig and --context")
        os.environ["KUBECONFIG"] = str(Path(args.kubeconfig).resolve())
        print(
            f"real run: collecting from Prometheus at {collection_config.prometheus_base_url}, "
            f"namespace {collection_config.namespace}, load target {args.target_url}, MQTT target "
            f"{args.mqtt_target or DEFAULT_MQTT_TARGET}. Inputs that "
            "cannot be read are recorded as unavailable (never as zero) and fail their own fidelity "
            "monitor -- see fidelity.collection in each run record.",
            file=sys.stderr,
        )
    else:
        print(_SYNTHETIC_BANNER, file=sys.stderr)

    result = run_campaign(
        bundle,
        seed=args.seed,
        out_dir=args.out,
        dry_run=args.dry_run,
        only_cell=args.only_cell,
        include_contingent_systems=args.include_contingent_systems,
        include_contingent_scenarios=args.include_contingent_scenarios,
        resume=not args.no_resume,
        collection_config=collection_config,
        target_url=args.target_url,
        mqtt_target=args.mqtt_target,
        expected_context=args.context,
        drain_timeout_seconds=args.drain_timeout,
        outage_schedule_path=Path(args.outage_schedule) if args.outage_schedule else None,
        minimum_per_cell=args.minimum_per_cell,
        campaign_id=args.campaign_id,
        lead_in_seconds=args.lead_in_seconds,
        lead_in_settle_seconds=args.lead_in_settle_seconds,
        lead_in_max_seconds=args.lead_in_max_seconds,
    )

    print(
        f"planned={len(result.planned_run_ids)} completed={len(result.completed_run_ids)} "
        f"resumed_skipped={len(result.resumed_skipped_run_ids)} invalid={len(result.invalid_run_ids)} "
        f"manifest={result.manifest_path}",
        file=sys.stderr,
    )
    if args.dry_run:
        print(_SYNTHETIC_BANNER, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
