"""Fidelity monitors (Mininet-HiFi style), docs/evaluation.md 'Fidelity monitors'.

Every run records: generator-vs-SUT CPU per cpuset, achieved vs intended
arrival rate (valid only within 1% of target), ``dropped_iterations``,
queue-depth bounds, throttling/thermal events, whether a degradation
scenario's degradation actually happened, and the steady-state check.
A run failing any monitor is marked invalid, with reasons recorded --
never silently dropped -- and flagged for repeat.

Every monitor also accepts ``None`` for an input that was **not measured**
(harness.live reports that explicitly, rather than substituting a zero) and
fails that check with a "not measured" reason. An unmeasured input must
never look like a passing one: a run whose generator CPU could not be read
is not a run whose generator CPU was fine.

The steady-state check calls the real
:func:`analysis.changepoint.detect_steady_state`, per the task constraint
that this is not reimplemented here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from analysis.changepoint import SteadyState, detect_steady_state

__all__ = [
    "FidelityCheck",
    "FidelityReport",
    "check_arrival_rate",
    "check_degradation_injected",
    "check_odte_lead_in",
    "check_dropped_iterations",
    "check_generator_vs_sut_cpu",
    "check_queue_depth_bounds",
    "check_steady_state",
    "check_throttling_events",
    "evaluate_fidelity",
]

# docs/evaluation.md: "a run is valid only if dropped_iterations = 0 and the
# achieved rate is within 1% of target".
ARRIVAL_RATE_TOLERANCE = 0.01


@dataclass(frozen=True)
class FidelityCheck:
    name: str
    passed: bool
    detail: str


def _not_measured(name: str, what: str) -> FidelityCheck:
    """A monitor whose input was never read. Always ``passed=False``: an
    absent measurement is not a passing one (harness.live's own convention,
    and preflight.py's 'report skipped, never guess' applied to data)."""
    return FidelityCheck(name, False, f"not measured: {what}")


def check_arrival_rate(
    intended_hz: float | None, achieved_hz: float | None, *, tolerance: float = ARRIVAL_RATE_TOLERANCE
) -> FidelityCheck:
    if intended_hz is None or achieved_hz is None:
        missing = "intended rate" if intended_hz is None else "achieved rate"
        return _not_measured("achieved_vs_intended_arrival_rate", missing)
    if intended_hz <= 0:
        raise ValueError("intended_hz must be > 0")
    deviation = abs(achieved_hz - intended_hz) / intended_hz
    passed = deviation <= tolerance
    detail = (
        f"achieved {achieved_hz:.4f} Hz vs intended {intended_hz:.4f} Hz "
        f"({deviation:.2%} deviation, tolerance {tolerance:.2%})"
    )
    return FidelityCheck("achieved_vs_intended_arrival_rate", passed, detail)


def check_dropped_iterations(dropped: int | None) -> FidelityCheck:
    if dropped is None:
        return _not_measured("dropped_iterations_zero", "no load-generator drop counter available")
    passed = dropped == 0
    return FidelityCheck("dropped_iterations_zero", passed, f"dropped_iterations={dropped}")


def check_queue_depth_bounds(
    queue_depth_samples: Sequence[float], *, max_depth: float | None
) -> FidelityCheck:
    """Bounds the testbed's INGRESS queue depth (ADR-0023): the MQTT queue the
    generator's publishes land in before the platform takes them. A backlog
    there means the testbed is not ingesting the offered load, which makes
    the run unrepresentative whatever arm is under test. The system under
    test's own consumer queues are deliberately not bounded here; how far
    they back up is an outcome, recorded as data."""
    if max_depth is None:
        return _not_measured("queue_depth_bounds", "no queue-depth bound configured")
    if not queue_depth_samples:
        return FidelityCheck("queue_depth_bounds", False, "no queue-depth samples recorded")
    peak = max(queue_depth_samples)
    passed = peak <= max_depth
    return FidelityCheck(
        "queue_depth_bounds", passed, f"peak ingress queue depth {peak:.1f} (bound {max_depth:.1f})"
    )


def check_generator_vs_sut_cpu(
    generator_cpu_fraction: float | None,
    sut_cpu_fraction: float | None,
    *,
    max_generator_fraction: float | None = 0.5,
) -> FidelityCheck:
    """Generator CPU should stay well below the SUT's, per cpuset, or the
    generator itself may be the bottleneck rather than the SUT."""
    if generator_cpu_fraction is None or sut_cpu_fraction is None or max_generator_fraction is None:
        return _not_measured("generator_vs_sut_cpu", "per-cpuset CPU accounting unavailable on this host")
    passed = generator_cpu_fraction <= max_generator_fraction
    detail = (
        f"generator cpuset CPU fraction {generator_cpu_fraction:.2%} vs SUT {sut_cpu_fraction:.2%} "
        f"(generator bound {max_generator_fraction:.2%})"
    )
    return FidelityCheck("generator_vs_sut_cpu", passed, detail)


def check_throttling_events(throttle_event_count: int | None) -> FidelityCheck:
    if throttle_event_count is None:
        return _not_measured("no_throttling_thermal_events", "thermal throttle counters unreadable")
    passed = throttle_event_count == 0
    return FidelityCheck("no_throttling_thermal_events", passed, f"throttle_event_count={throttle_event_count}")


def check_odte_lead_in(lead_in: Mapping[str, Any]) -> FidelityCheck:
    """A run whose ODTE lead-in was asked for and did not happen is invalid.

    Without it the collector's window starts empty and the measured ODTE
    includes the warm-up every arm shares, which is what made campaign 1's
    arms indistinguishable on ODTE (04/10/2026). A failed lead-in would put
    that back silently, with every other monitor passing.
    """
    name = "odte_lead_in"
    if lead_in.get("applied"):
        return FidelityCheck(
            name, True, f"{lead_in.get('requested_seconds', 0):g}s lead-in completed "
            f"in {lead_in.get('elapsed_seconds', 0):.1f}s",
        )
    detail = lead_in.get("reason") or "lead-in did not complete"
    if "exit_code" in lead_in:
        detail = f"lead-in exited {lead_in['exit_code']}: {lead_in.get('stderr_tail') or 'no stderr'}"
    return FidelityCheck(name, False, detail)


def check_degradation_injected(*, scenario_kind: str, injection: object | None) -> FidelityCheck:
    """A degradation scenario whose degradation did not happen is invalid.

    This monitor exists because of what its absence allowed. Until
    13/09/2026 the injectors in
    ``experiments/scenarios/degradation-injectors.json`` were loaded,
    validated, cross-referenced against the scenarios naming them -- and
    never executed. ``smart-city-5n-device-dropout`` would therefore have run
    as an ordinary steady-load run: every metric collected, every monitor
    passed, a run record indistinguishable from a valid one, and four
    pre-registered criteria decided on it. There was nothing anywhere that
    would have noticed.

    So the check is the plain question. Did the thing this scenario is named
    after occur? Nothing is inferred from the metrics, because the whole
    failure mode is that the metrics look fine.

    ``injection`` is a :class:`harness.inject.InjectionOutcome` or ``None``;
    typed loosely so this module keeps depending on nothing (the
    steady-state import aside).
    """
    name = "degradation_injected"
    if scenario_kind != "degradation":
        if injection is not None:
            # Not an error, but not silent either: a load-shape scenario
            # carrying an injector means the run matrix and the scenario
            # kinds disagree about what this run is.
            return FidelityCheck(
                name, True, f"scenario kind {scenario_kind!r} is not a degradation scenario, yet it injected one"
            )
        return FidelityCheck(name, True, f"scenario kind {scenario_kind!r}: no degradation expected")
    if injection is None:
        return FidelityCheck(
            name,
            False,
            "this is a degradation scenario and NO injector ran: the run measured undegraded "
            "behaviour under a degradation scenario's name",
        )
    if not getattr(injection, "applied", False):
        return FidelityCheck(name, False, f"injection did not take effect: {getattr(injection, 'detail', '')}")
    onset = getattr(injection, "onset_epoch_seconds", None)
    recovery = getattr(injection, "recovery_epoch_seconds", None)
    plan = getattr(injection, "plan", None)
    injector_id = getattr(plan, "injector_id", "?")
    if recovery is None:
        return FidelityCheck(
            name,
            False,
            f"{injector_id} was applied at {onset:.3f} but never recovered: the run's post-recovery "
            f"phase is not the phase the scenario describes, and the testbed may still be impaired",
        )
    return FidelityCheck(
        name,
        True,
        f"{injector_id} applied at {onset:.3f}, recovered at {recovery:.3f} "
        f"({recovery - onset:.1f}s), timed by {getattr(injection, 'source', '?')}",
    )


def check_steady_state(
    series: Sequence[float], *, min_segment_length: int = 5, minimum_steady_length: int | None = None
) -> tuple[FidelityCheck, SteadyState]:
    if not series:
        # `detect_steady_state` raises on an empty series, which is correct
        # for an analysis function but wrong here: a real run whose
        # throughput series could not be collected at all is a run with an
        # unmeasured monitor, not a crash. Reported the same way as every
        # other unmeasured input -- the run is invalid, with a reason.
        reason = "no throughput series was collected for this run"
        return (
            _not_measured("steady_state_reached", reason),
            SteadyState(reached=False, start_index=None, warmup_samples=0, reason=f"not measured: {reason}"),
        )
    result = detect_steady_state(
        series, min_segment_length=min_segment_length, minimum_steady_length=minimum_steady_length
    )
    return FidelityCheck("steady_state_reached", result.reached, result.reason), result


@dataclass(frozen=True)
class FidelityReport:
    checks: tuple[FidelityCheck, ...]
    steady_state: SteadyState
    valid: bool
    reasons: tuple[str, ...]


def evaluate_fidelity(
    *,
    intended_rate_hz: float | None,
    achieved_rate_hz: float | None,
    dropped_iterations: int | None,
    queue_depth_samples: Sequence[float],
    max_queue_depth: float | None,
    generator_cpu_fraction: float | None,
    sut_cpu_fraction: float | None,
    max_generator_cpu_fraction: float | None = 0.5,
    throttle_event_count: int | None,
    steady_state_series: Sequence[float],
    rate_tolerance: float = ARRIVAL_RATE_TOLERANCE,
    min_segment_length: int = 5,
    minimum_steady_length: int | None = None,
    scenario_kind: str = "load_shape",
    injection: object | None = None,
    queue_achieved_rate_hz: float | None = None,
    check_queue_rate: bool = False,
    http_failed_rate: float | None = None,
    check_http_failures: bool = False,
    lead_in: Mapping[str, Any] | None = None,
) -> FidelityReport:
    """Run every fidelity monitor and combine them into one report.

    A run failing *any* monitor is ``valid=False`` with every failing
    reason listed -- callers (run.py) flag it for repeat, they never drop it.
    """
    steady_check, steady_state = check_steady_state(
        steady_state_series, min_segment_length=min_segment_length, minimum_steady_length=minimum_steady_length
    )
    queue_checks: tuple[FidelityCheck, ...] = ()
    if check_queue_rate:
        queue_check = check_arrival_rate(intended_rate_hz, queue_achieved_rate_hz, tolerance=rate_tolerance)
        queue_checks = (FidelityCheck(
            "queue_achieved_vs_intended_arrival_rate", queue_check.passed, queue_check.detail
        ),)
    http_checks: tuple[FidelityCheck, ...] = ()
    if check_http_failures:
        http_checks = (
            _not_measured("http_requests_successful", "k6 http_req_failed rate")
            if http_failed_rate is None else
            FidelityCheck("http_requests_successful", http_failed_rate == 0,
                          f"http_req_failed rate={http_failed_rate:.4%}"),
        )
    lead_in_checks = () if lead_in is None else (check_odte_lead_in(lead_in),)
    checks = (
        check_arrival_rate(intended_rate_hz, achieved_rate_hz, tolerance=rate_tolerance),
        *queue_checks,
        *http_checks,
        check_dropped_iterations(dropped_iterations),
        check_queue_depth_bounds(queue_depth_samples, max_depth=max_queue_depth),
        check_generator_vs_sut_cpu(
            generator_cpu_fraction, sut_cpu_fraction, max_generator_fraction=max_generator_cpu_fraction
        ),
        check_throttling_events(throttle_event_count),
        check_degradation_injected(scenario_kind=scenario_kind, injection=injection),
        *lead_in_checks,
        steady_check,
    )
    reasons = tuple(f"{c.name}: {c.detail}" for c in checks if not c.passed)
    return FidelityReport(checks=checks, steady_state=steady_state, valid=not reasons, reasons=reasons)
