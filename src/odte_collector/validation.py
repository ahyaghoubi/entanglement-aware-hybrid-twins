"""The RQ1 validation harness: accuracy of the collector against ground truth.

``docs/evaluation.md`` (Threats to validity, Construct) requires: "ODTE
Collector accuracy itself is validated against a synthetic trace with known
T/R/A before any comparative claims (RQ1)." This module is that harness:

1. :func:`generate_pt_to_dt_trace` deterministically builds a PT->DT event
   trace (producer + receipt timestamps) for a target Timeliness and target
   Reliability, by construction — the ground truth is known exactly (up to
   integer rounding of instance counts), not estimated.
2. :func:`run_validation` feeds that trace through the *real* collector code
   path (``server.Collector.process_cloudevent``, in-process, driven by a
   ``ktwin_common.timeutil.FixedClock``) and compares the measured T, R, A,
   ODTE against the ground truth.
3. ``python3 -m odte_collector.validation`` runs a small (T, R) grid, prints a
   target-vs-measured table, and exits non-zero if any error exceeds
   ``--tolerance`` (default 0.01).

Scope: this harness validates the PT->DT direction only (A = 1 by definition
there, so T and R are the only quantities with actual estimation error to
check). DT->PT correctness is covered by unit tests in
``test_odte_collector.py`` instead, since it depends on request/ack
correlation rather than a single-histogram ground truth.
"""

from __future__ import annotations

import argparse
import json
import random
import time
from dataclasses import dataclass
from typing import Sequence

from ktwin_common.cloudevents import CloudEvent, to_http
from ktwin_common.httpclient import Transport, UrllibTransport
from ktwin_common.promtext import Registry
from ktwin_common.timeutil import FixedClock

from .config import DEFAULT_HISTOGRAM_BUCKETS, CollectorConfig, TwinInterfaceConfig
from .server import REAL_EVENT_TYPE_PREFIX, Collector

__all__ = [
    "LiveCollectorConfig",
    "SyntheticEvent",
    "SyntheticTrace",
    "ValidationResult",
    "generate_pt_to_dt_trace",
    "run_live_validation",
    "run_validation",
]


@dataclass(frozen=True)
class SyntheticEvent:
    """One synthetic update: when the PT produced it, when the DT received it."""

    producer_time: float
    receipt_time: float


@dataclass(frozen=True)
class SyntheticTrace:
    """A deterministic PT->DT trace with known ground-truth T and R."""

    interface: str
    instance: str
    desired_timeliness_td: float
    nominal_update_period: float
    duration_seconds: float
    events: tuple[SyntheticEvent, ...]
    target_timeliness: float
    target_reliability: float


def generate_pt_to_dt_trace(
    *,
    target_timeliness: float,
    target_reliability: float,
    duration_seconds: float,
    nominal_update_period: float,
    desired_timeliness_td: float,
    seed: int,
    interface: str = "synthetic",
    instance: str = "synthetic-1",
    late_observation_span: float | None = None,
) -> SyntheticTrace:
    """Build a deterministic PT->DT trace with known ground-truth T and R.

    Construction: ``duration_seconds / nominal_update_period`` candidate
    update slots are laid out on a regular grid. ``target_reliability`` of
    those slots actually produce an event (the rest model dropped updates,
    Eq. 5's numerator); of the events produced, ``target_timeliness`` of them
    get an observation strictly below T_d (drawn uniformly from
    ``[0, T_d)``) and the remainder get one strictly above T_d (drawn from
    ``(T_d, T_d + late_observation_span]``) — so Eq. (4)'s empirical CDF at
    T_d equals ``target_timeliness`` exactly whenever the counts involved are
    exact integers (``round()`` is used and documented, not hidden, when they
    are not).
    """
    if not 0.0 <= target_timeliness <= 1.0:
        raise ValueError("target_timeliness must be within [0, 1]")
    if not 0.0 <= target_reliability <= 1.0:
        raise ValueError("target_reliability must be within [0, 1]")
    if nominal_update_period <= 0 or desired_timeliness_td <= 0 or duration_seconds <= 0:
        raise ValueError("nominal_update_period, desired_timeliness_td and duration_seconds must be > 0")

    rng = random.Random(seed)
    late_span = late_observation_span if late_observation_span is not None else desired_timeliness_td

    num_slots = round(duration_seconds / nominal_update_period)
    if num_slots <= 0:
        raise ValueError("duration_seconds must cover at least one nominal_update_period")

    num_delivered = round(num_slots * target_reliability)
    delivered_slots = sorted(rng.sample(range(num_slots), num_delivered)) if num_delivered else []

    num_on_time = round(num_delivered * target_timeliness)
    on_time_flags = [True] * num_on_time + [False] * (num_delivered - num_on_time)
    rng.shuffle(on_time_flags)

    events: list[SyntheticEvent] = []
    for slot, on_time in zip(delivered_slots, on_time_flags):
        producer_time = slot * nominal_update_period
        if on_time:
            delay = rng.uniform(0.0, desired_timeliness_td * 0.999)
        else:
            delay = desired_timeliness_td + rng.uniform(1e-6, late_span)
        events.append(SyntheticEvent(producer_time=producer_time, receipt_time=producer_time + delay))

    events.sort(key=lambda e: e.receipt_time)
    return SyntheticTrace(
        interface=interface,
        instance=instance,
        desired_timeliness_td=desired_timeliness_td,
        nominal_update_period=nominal_update_period,
        duration_seconds=duration_seconds,
        events=tuple(events),
        target_timeliness=target_timeliness,
        target_reliability=target_reliability,
    )


@dataclass(frozen=True)
class ValidationResult:
    """Ground truth vs measured, for one synthetic trace."""

    label: str
    target_timeliness: float
    target_reliability: float
    target_odte: float
    measured_timeliness: float | None
    measured_reliability: float
    measured_availability: float
    measured_odte: float | None
    timeliness_error: float | None
    reliability_error: float
    odte_error: float | None

    def within(self, tolerance: float) -> bool:
        errors = [self.reliability_error]
        if self.timeliness_error is not None:
            errors.append(self.timeliness_error)
        if self.odte_error is not None:
            errors.append(self.odte_error)
        return all(error <= tolerance for error in errors)


def run_validation(trace: SyntheticTrace, *, tolerance: float = 0.01) -> ValidationResult:
    """Feed ``trace`` through the real collector code path and compare to ground truth."""
    clock = FixedClock(0.0)
    interface_cfg = TwinInterfaceConfig(
        name=trace.interface,
        desired_timeliness_td=trace.desired_timeliness_td,
        nominal_update_period=trace.nominal_update_period,
    )
    # window_seconds == the whole trace duration, so "the window" is exactly
    # the trace and no events are pruned before the end-of-trace read.
    buckets = tuple(sorted({*DEFAULT_HISTOGRAM_BUCKETS, trace.desired_timeliness_td}))
    config = CollectorConfig(
        window_seconds=trace.duration_seconds,
        interfaces={trace.interface: interface_cfg},
        histogram_buckets=buckets,
    )
    collector = Collector(config, clock=clock, registry=Registry())

    for index, synthetic in enumerate(trace.events):
        clock.set(synthetic.receipt_time)
        event = CloudEvent(
            id=f"{trace.instance}-{index}",
            source=trace.instance,
            type=f"{REAL_EVENT_TYPE_PREFIX}{trace.interface}",
            time=synthetic.producer_time,
        )
        status, body = collector.process_cloudevent(event, receipt_time=synthetic.receipt_time)
        if status != 204:
            raise RuntimeError(f"synthetic event rejected by the collector: {body}")

    clock.set(trace.duration_seconds)
    collector.recompute_gauges(clock.now())
    result = collector.store.odte_pt_to_dt(
        trace.interface, trace.instance, trace.desired_timeliness_td, interface_cfg.expected_update_rate_hz
    )

    target_odte = trace.target_timeliness * trace.target_reliability  # Eq. (6), A = 1
    timeliness_error = abs(result.timeliness - trace.target_timeliness) if result.timeliness is not None else None
    reliability_error = abs(result.reliability - trace.target_reliability)
    odte_error = abs(result.odte - target_odte) if result.odte is not None else None

    return ValidationResult(
        label=f"T={trace.target_timeliness:.2f},R={trace.target_reliability:.2f}",
        target_timeliness=trace.target_timeliness,
        target_reliability=trace.target_reliability,
        target_odte=target_odte,
        measured_timeliness=result.timeliness,
        measured_reliability=result.reliability,
        measured_availability=result.availability,
        measured_odte=result.odte,
        timeliness_error=timeliness_error,
        reliability_error=reliability_error,
        odte_error=odte_error,
    )


@dataclass(frozen=True)
class LiveCollectorConfig:
    """The *deployed* collector's own config for one interface -- read these
    off its ConfigMap (``src/manifests/collector/configmap.yaml``), not from
    preference. A mismatch here does not error: :func:`run_live_validation`
    silently compares its measurement against the wrong target."""

    interface: str
    instance: str
    desired_timeliness_td: float
    nominal_update_period: float
    window_seconds: float


def _plan_live_event_delays(
    *,
    target_timeliness: float,
    target_reliability: float,
    expected_slots: float,
    desired_timeliness_td: float,
    seed: int,
) -> list[float]:
    """Backdating delays (``t_DT - t_PT``) for events to POST *right now*.

    A live collector's Eq. (5) reliability is a raw count of observations
    currently in its window divided by ``window_seconds`` (see
    ``windows.py::reliability_pt_to_dt``) -- real elapsed time *between*
    sends does not enter it at all -- and Eq. (4) timeliness is decided per
    event, purely from that event's own ``value`` (its backdated ``time``
    versus receipt). So, unlike :func:`generate_pt_to_dt_trace`, no slot
    schedule or real-time pacing is needed: sending ``round(expected_slots *
    target_reliability)`` events, each individually backdated on the correct
    side of ``desired_timeliness_td``, reproduces the target exactly whenever
    the counts involved are exact integers (same rounding discipline as
    ``generate_pt_to_dt_trace``, documented there, not hidden here either).
    """
    if not 0.0 <= target_timeliness <= 1.0:
        raise ValueError("target_timeliness must be within [0, 1]")
    if not 0.0 <= target_reliability <= 1.0:
        raise ValueError("target_reliability must be within [0, 1]")

    rng = random.Random(seed)
    num_delivered = round(expected_slots * target_reliability)
    num_on_time = round(num_delivered * target_timeliness)
    delays = [rng.uniform(0.0, desired_timeliness_td * 0.999) for _ in range(num_on_time)]
    delays += [
        desired_timeliness_td + rng.uniform(1e-6, desired_timeliness_td)
        for _ in range(num_delivered - num_on_time)
    ]
    rng.shuffle(delays)
    return delays


def run_live_validation(
    live: LiveCollectorConfig,
    *,
    base_url: str,
    target_timeliness: float,
    target_reliability: float,
    seed: int = 2026,
    tolerance: float = 0.15,
    transport: Transport | None = None,
    settle_seconds: float = 1.0,
    request_timeout: float = 5.0,
    inter_event_delay: float = 0.05,
) -> ValidationResult:
    """Feed a small, precisely-planned event burst to a *deployed* collector
    over real HTTP, then read back its own ``/odte`` snapshot -- the sprint
    plan's "run the actual RQ1 validation against this live instance rather
    than in-process" check that ``docs/bring-up-log.md`` records as
    "deliberately not attempted" (no live-HTTP mode existed until this one).

    This is a plausibility/integration check, not a repeat of
    :func:`run_validation`'s tight construct-validity proof: real HTTP, JSON
    (de)serialisation and process-scheduling overhead all apply here and not
    there, so use a looser ``tolerance`` than that function's. ``live``'s
    three timing fields must equal the deployed collector's own configured
    values for ``live.interface`` exactly (see :class:`LiveCollectorConfig`);
    everything else about pacing is explained in
    :func:`_plan_live_event_delays`.
    """
    transport = transport or UrllibTransport()
    base_url = base_url.rstrip("/")
    expected_slots = live.window_seconds / live.nominal_update_period
    delays = _plan_live_event_delays(
        target_timeliness=target_timeliness,
        target_reliability=target_reliability,
        expected_slots=expected_slots,
        desired_timeliness_td=live.desired_timeliness_td,
        seed=seed,
    )

    for index, delay in enumerate(delays):
        event = CloudEvent(
            id=f"{live.instance}-live-{seed}-{index}",
            source=live.instance,
            type=f"{REAL_EVENT_TYPE_PREFIX}{live.interface}",
            time=time.time() - delay,
        )
        headers, body = to_http(event, structured=False)
        status, _headers, resp_body = transport.request(
            "POST", f"{base_url}/events", headers, body, request_timeout
        )
        if status != 204:
            raise RuntimeError(f"live collector rejected event {index}: HTTP {status} {resp_body!r}")
        if inter_event_delay > 0:
            time.sleep(inter_event_delay)

    time.sleep(settle_seconds)
    status, _headers, resp_body = transport.request("GET", f"{base_url}/odte", {}, None, request_timeout)
    if status != 200:
        raise RuntimeError(f"live collector /odte snapshot failed: HTTP {status} {resp_body!r}")
    snapshot = json.loads(resp_body)
    instance_payload = snapshot.get("instances", {}).get(live.instance)
    if instance_payload is None:
        raise RuntimeError(
            f"live collector reports nothing for instance {live.instance!r} -- "
            f"is {live.interface!r} configured there, and is base_url correct?"
        )
    pt = instance_payload["pt_to_dt"]

    target_odte = target_timeliness * target_reliability
    measured_timeliness = pt["timeliness"]
    measured_reliability = pt["reliability"] if pt["reliability"] is not None else 0.0
    measured_odte = pt["odte"]
    timeliness_error = abs(measured_timeliness - target_timeliness) if measured_timeliness is not None else None
    reliability_error = abs(measured_reliability - target_reliability)
    odte_error = abs(measured_odte - target_odte) if measured_odte is not None else None

    return ValidationResult(
        label=f"LIVE T={target_timeliness:.2f},R={target_reliability:.2f}",
        target_timeliness=target_timeliness,
        target_reliability=target_reliability,
        target_odte=target_odte,
        measured_timeliness=measured_timeliness,
        measured_reliability=measured_reliability,
        measured_availability=pt["availability"] if pt["availability"] is not None else 0.0,
        measured_odte=measured_odte,
        timeliness_error=timeliness_error,
        reliability_error=reliability_error,
        odte_error=odte_error,
    )


def _default_grid() -> list[tuple[float, float]]:
    timeliness_values = [0.0, 0.25, 0.5, 0.9, 1.0]
    reliability_values = [0.5, 0.75, 1.0]
    return [(t, r) for t in timeliness_values for r in reliability_values]


def _fmt(value: float | None, digits: int = 3) -> str:
    return f"{value:.{digits}f}" if value is not None else "n/a"


_COLUMNS = (
    f"{'target T':>10} {'meas T':>8} {'err T':>8}  "
    f"{'target R':>10} {'meas R':>8} {'err R':>8}  "
    f"{'target ODTE':>12} {'meas ODTE':>10} {'err ODTE':>9}  ok"
)


def _format_row(res: ValidationResult, tolerance: float) -> tuple[str, bool]:
    ok = res.within(tolerance)
    row = (
        f"{res.target_timeliness:>10.3f} {_fmt(res.measured_timeliness, 3):>8} {_fmt(res.timeliness_error, 3):>8}  "
        f"{res.target_reliability:>10.3f} {res.measured_reliability:>8.3f} {res.reliability_error:>8.3f}  "
        f"{res.target_odte:>12.3f} {_fmt(res.measured_odte, 3):>10} {_fmt(res.odte_error, 3):>9}  "
        f"{'OK' if ok else 'FAIL'}"
    )
    return row, ok


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="odte_collector.validation",
        description="RQ1 validation harness: run synthetic PT->DT traces with known ground-truth "
        "Timeliness/Reliability through the real ODTE Collector code path and report measured vs "
        "target values (construct validity, docs/evaluation.md 'Threats to validity').",
    )
    parser.add_argument("--tolerance", type=float, default=0.01, help="max acceptable absolute error (default: 0.01)")
    parser.add_argument(
        "--duration",
        type=float,
        default=500.0,
        help="trace duration in seconds (default: 500.0 -> 500 update slots at the default "
        "1s nominal period, small enough to run instantly and large enough that integer "
        "rounding of target fractions stays well under the default tolerance)",
    )
    parser.add_argument(
        "--nominal-update-period", type=float, default=1.0, help="seconds between nominal updates (default: 1.0)"
    )
    parser.add_argument("--desired-timeliness-td", type=float, default=0.2, help="T_d in seconds (default: 0.2)")
    parser.add_argument("--seed", type=int, default=1234, help="RNG seed for trace generation (default: 1234)")
    parser.add_argument(
        "--live",
        metavar="BASE_URL",
        default=None,
        help="ALSO run a small live-HTTP check against a deployed collector at this base URL "
        "(e.g. http://localhost:8080) -- a plausibility check that the live HTTP path reproduces "
        "this same construct, not a replacement for the in-process grid above",
    )
    parser.add_argument("--live-interface", default="ngsi-ld-city-parkingspot")
    parser.add_argument("--live-instance", default="ngsi-ld-city-parkingspot-rq1check")
    parser.add_argument(
        "--live-desired-timeliness-td",
        type=float,
        default=2.0,
        help="must equal the live collector's OWN configured value for --live-interface -- "
        "a mismatch compares against the wrong target silently, it does not error (default: 2.0, "
        "matching src/manifests/collector/configmap.yaml's ngsi-ld-city-parkingspot entry)",
    )
    parser.add_argument(
        "--live-nominal-update-period",
        type=float,
        default=30.0,
        help="must equal the live collector's OWN configured value for --live-interface (see above; default: 30.0)",
    )
    parser.add_argument(
        "--live-window-seconds",
        type=float,
        default=300.0,
        help="must equal the live collector's OWN configured window_seconds (see above; default: 300.0)",
    )
    parser.add_argument("--live-tolerance", type=float, default=0.15, help="looser than --tolerance: real HTTP/JSON overhead applies")
    parser.add_argument("--live-seed", type=int, default=2026)
    args = parser.parse_args(argv)

    results = [
        run_validation(
            generate_pt_to_dt_trace(
                target_timeliness=t,
                target_reliability=r,
                duration_seconds=args.duration,
                nominal_update_period=args.nominal_update_period,
                desired_timeliness_td=args.desired_timeliness_td,
                seed=args.seed,
            ),
            tolerance=args.tolerance,
        )
        for t, r in _default_grid()
    ]

    print(_COLUMNS)
    print("-" * len(_COLUMNS))
    all_within = True
    for res in results:
        row, ok = _format_row(res, args.tolerance)
        all_within = all_within and ok
        print(row)
    print()
    print(f"tolerance={args.tolerance}  all_within_tolerance={all_within}")

    if args.live:
        live_cfg = LiveCollectorConfig(
            interface=args.live_interface,
            instance=args.live_instance,
            desired_timeliness_td=args.live_desired_timeliness_td,
            nominal_update_period=args.live_nominal_update_period,
            window_seconds=args.live_window_seconds,
        )
        print()
        print(f"Live check against {args.live} -- interface={live_cfg.interface!r} instance={live_cfg.instance!r}")
        print(
            f"  (assuming the live collector's own config: desired_timeliness_td={live_cfg.desired_timeliness_td}, "
            f"nominal_update_period={live_cfg.nominal_update_period}, window_seconds={live_cfg.window_seconds} "
            "-- check these against src/manifests/collector/configmap.yaml if this looks wrong)"
        )
        print(_COLUMNS)
        print("-" * len(_COLUMNS))
        live_all_within = True
        # Edge cases with zero rounding gap at any expected_slots count, matching
        # test_odte_validation.py's own in-process edge-case choices (T=1.0, T=0.0, R=0.5).
        # Each gets its own instance id: they share one live collector process and its
        # window_seconds, so reusing one instance across grid points would let an
        # earlier point's events leak into the next one's count-in-window.
        for t, r in ((1.0, 1.0), (0.0, 0.5)):
            grid_cfg = LiveCollectorConfig(
                interface=live_cfg.interface,
                instance=f"{live_cfg.instance}-t{t:.2f}-r{r:.2f}",
                desired_timeliness_td=live_cfg.desired_timeliness_td,
                nominal_update_period=live_cfg.nominal_update_period,
                window_seconds=live_cfg.window_seconds,
            )
            live_result = run_live_validation(
                grid_cfg,
                base_url=args.live,
                target_timeliness=t,
                target_reliability=r,
                seed=args.live_seed,
                tolerance=args.live_tolerance,
            )
            row, ok = _format_row(live_result, args.live_tolerance)
            live_all_within = live_all_within and ok
            print(row)
        print()
        print(f"live tolerance={args.live_tolerance}  live_all_within_tolerance={live_all_within}")
        all_within = all_within and live_all_within

    return 0 if all_within else 1


if __name__ == "__main__":
    raise SystemExit(main())
