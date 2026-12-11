"""The A in MAPE-K: pure functions from (Snapshot, Knowledge) to an Assessment.

Governing docs: docs/design.md#the-entanglement-aware-controller-eac (policy
inputs), #the-eac-as-a-mape-k-loop ("Analyse = compare to per-twin targets /
forecast") and the burst-guard paragraph ("whenever observed arrivals leave
the forecast's confidence band, forecast-driven pre-scaling is suspended in
favour of the reactive queue-depth floor").

This module performs **no I/O and reads no clock**. :func:`assess` takes the
already-collected :class:`~eac.monitor.Snapshot` (which carries its own
``collected_at``, produced by monitor.py's injected clock) and the current
:class:`~eac.knowledge.Knowledge`, and returns one :class:`Assessment` per
interface. It must be called *before* ``knowledge.record_observation`` for
the same tick, so "previous sample" and "current sample" are genuinely two
different points in time (see knowledge.py's docstring on ordering).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .knowledge import InterfaceState, InterfaceTargets, Knowledge, PolicyConfig
from .monitor import InterfaceObservation, Snapshot

__all__ = ["Assessment", "assess"]


@dataclass(frozen=True)
class Assessment:
    """Everything plan.py needs to decide, for one interface, at one tick."""

    interface: str
    stale: bool
    stale_reason: str | None

    odte: float | None
    odte_error: float | None  # target - odte; positive means below target
    odte_breaching: bool  # odte < target - hysteresis_band
    odte_comfortable: bool  # odte >= target + revert_odte_headroom

    queue_ready: int | None  # messages_ready only, for reporting; rules read ``backlog``
    queue_trend: str  # "rising" | "falling" | "steady" | "unknown"
    estimated_drain_seconds: float | None  # None = unknown, math.inf = not draining at all
    load_high: bool

    forecast_value: float | None
    forecast_horizon_seconds: float | None
    burst_guard_active: bool  # True suspends forecast-driven pre-scaling (design.md burst guard)

    comfortable: bool  # odte_comfortable AND load not high AND not stale — gates the H5 revert

    # Campaign 2 (05/10/2026): which breaches a platform lever can fix.
    control_timeliness: float | None = None  # weakest-instance T at T_d over the control window
    timeliness_breaching: bool = False  # control_timeliness < target - band
    # A breach the platform causes and can fix: timeliness is below target,
    # or ODTE is and the interface's own queue is backlogged. The second arm
    # matters: a completely stuck twin completes nothing, so it has no
    # timeliness to read, but its queue grows.
    platform_breaching: bool = False
    # ODTE below target with timeliness met and no backlog: a reliability or
    # availability deficit at the source (a silent device). No mode or
    # replica change brings back events that were never sent.
    source_side_breach: bool = False
    # Arrivals (RabbitMQ publish rate, events/s) and whether they exceed one
    # replica's capacity_hz: the load a microservice form is for (ADR-0034).
    arrival_rate: float | None = None
    steady_load: bool = False  # reported only; ADR-0039 removed it as a switch trigger

    # ADR-0039 Decision 1: ready + unacknowledged, what every rule reads.
    backlog: int | None = None
    # ADR-0039 Decision 3. ``serverless_exhausted`` is True only on an
    # observed exhaustion; unavailable inputs never make it True.
    serverless_exhausted: bool = False
    exhaustion_reason: str | None = None
    behind: bool = False
    behind_reason: str | None = None
    # The raw exhaustion inputs, for the action log (None = unavailable).
    serverless_ready_pods: float | None = None
    serverless_max_scale: int | None = None
    unschedulable_pods: float | None = None
    quota_free_cpu_cores: float | None = None
    quota_free_pods: float | None = None


def assess(snapshot: Snapshot, knowledge: Knowledge) -> dict[str, Assessment]:
    """Assess every interface declared in ``knowledge.targets``."""
    return {
        name: _assess_one(
            name,
            snapshot.interfaces.get(name),
            knowledge.targets[name],
            knowledge.state[name],
            knowledge.config,
            snapshot.collected_at,
        )
        for name in knowledge.targets
    }


def _assess_one(
    interface: str,
    obs: InterfaceObservation | None,
    targets: InterfaceTargets,
    state: InterfaceState,
    config: PolicyConfig,
    collected_at: float,
) -> Assessment:
    stale, stale_reason = _staleness(obs, config, collected_at)

    odte = obs.odte.value if obs is not None else None
    odte_error = (targets.odte_target - odte) if odte is not None else None
    odte_breaching = odte is not None and odte < (targets.odte_target - config.hysteresis_band)
    odte_comfortable = odte is not None and odte >= (targets.odte_target + config.revert_odte_headroom)

    queue = obs.queue if obs is not None else None
    queue_ready = queue.messages_ready if queue is not None else None
    # ADR-0039 Decision 1: the backlog, not messages_ready, in every rule
    # (the trend, the drain estimate, load_high, and revert comfort).
    backlog = queue.backlog if queue is not None else None
    trend, net_rate = _queue_trend(state.queue_history, collected_at, backlog, config)
    drain_seconds = _estimate_drain_seconds(
        backlog, queue.publish_rate if queue is not None else None, net_rate
    )
    load_high = backlog is not None and backlog >= config.high_load_queue_threshold
    load_low = backlog is not None and backlog <= config.revert_load_threshold

    forecast = obs.forecast if obs is not None else None
    burst_guard_active = _burst_guard(forecast, queue)

    comfortable = (not stale) and odte_comfortable and load_low

    control_t = obs.control_timeliness.value if obs is not None else None
    timeliness_breaching = (
        (not stale) and control_t is not None and control_t < (targets.odte_target - config.hysteresis_band)
    )
    backlogged = load_high or trend == "rising"
    platform_breaching = timeliness_breaching or (odte_breaching and not stale and backlogged)
    source_side_breach = odte_breaching and not stale and not platform_breaching

    arrival_rate = queue.publish_rate if queue is not None else None
    if targets.capacity_hz is not None:
        steady_load = (not stale) and arrival_rate is not None and arrival_rate > targets.capacity_hz
    else:
        # Without a measured capacity, the queue threshold is the only
        # evidence of more load than one replica handles.
        steady_load = (not stale) and load_high

    exhausted, exhaustion_reason = _serverless_exhausted(obs, targets, config)
    behind_reasons = []
    if timeliness_breaching and control_t is not None:
        behind_reasons.append(
            f"control timeliness {control_t:.3f} < target {targets.odte_target:.3f} - band {config.hysteresis_band:.3f}"
        )
    if (not stale) and trend == "rising":
        behind_reasons.append(f"backlog rising ({backlog})")
    behind = bool(behind_reasons)

    return Assessment(
        interface=interface,
        stale=stale,
        stale_reason=stale_reason,
        odte=odte,
        odte_error=odte_error,
        odte_breaching=odte_breaching and not stale,
        odte_comfortable=odte_comfortable,
        queue_ready=queue_ready,
        queue_trend=trend,
        estimated_drain_seconds=drain_seconds,
        load_high=load_high,
        forecast_value=forecast.value if forecast is not None else None,
        forecast_horizon_seconds=forecast.horizon_seconds if forecast is not None else None,
        burst_guard_active=burst_guard_active,
        control_timeliness=control_t,
        timeliness_breaching=timeliness_breaching,
        platform_breaching=platform_breaching,
        source_side_breach=source_side_breach,
        comfortable=comfortable,
        arrival_rate=arrival_rate,
        steady_load=steady_load,
        backlog=backlog,
        serverless_exhausted=exhausted,
        exhaustion_reason=exhaustion_reason,
        behind=behind,
        behind_reason="; ".join(behind_reasons) or None,
        serverless_ready_pods=obs.serverless_ready_pods.value if obs is not None else None,
        serverless_max_scale=targets.serverless_max_scale,
        unschedulable_pods=obs.unschedulable_pods.value if obs is not None else None,
        quota_free_cpu_cores=obs.quota_free_cpu_cores.value if obs is not None else None,
        quota_free_pods=obs.quota_free_pods.value if obs is not None else None,
    )


def _serverless_exhausted(
    obs: InterfaceObservation | None, targets: InterfaceTargets, config: PolicyConfig
) -> tuple[bool, str | None]:
    """ADR-0039 Decision 3: is the serverless form observed unable to get
    the pods it needs?

    Any one arm, observed, suffices: ready pods at ``maxScale``; a twin pod
    the scheduler cannot place; or a namespace quota with less headroom than
    one twin pod (CPU below ``quota_pod_cpu_cores``, or no pod slot), which
    is when the quota rejects the next pod. An input that is unavailable
    (``None``) contributes nothing, so missing data can never cause a switch.
    """
    if obs is None:
        return False, None
    reasons: list[str] = []
    ready = obs.serverless_ready_pods.value
    if ready is not None and ready >= targets.serverless_max_scale:
        reasons.append(f"ready pods {ready:.0f} at maxScale {targets.serverless_max_scale}")
    unschedulable = obs.unschedulable_pods.value
    if unschedulable is not None and unschedulable > 0:
        reasons.append(f"{unschedulable:.0f} pod(s) unschedulable")
    free_cpu = obs.quota_free_cpu_cores.value
    if free_cpu is not None and free_cpu < config.quota_pod_cpu_cores:
        reasons.append(f"quota CPU headroom {free_cpu:.3f} < one pod's {config.quota_pod_cpu_cores:.3f} cores")
    free_pods = obs.quota_free_pods.value
    if free_pods is not None and free_pods < 1:
        reasons.append(f"quota pod headroom {free_pods:.0f}")
    return bool(reasons), ("; ".join(reasons) or None)


def _staleness(
    obs: InterfaceObservation | None, config: PolicyConfig, collected_at: float
) -> tuple[bool, str | None]:
    if obs is None:
        return True, "no observation for this interface"
    if obs.odte.value is None:
        return True, "ODTE sample missing or non-numeric"
    if obs.odte.timestamp is not None:
        age = collected_at - obs.odte.timestamp
        if age > config.staleness_seconds:
            return True, f"ODTE sample is {age:.1f}s old (> {config.staleness_seconds}s)"
    return False, None


def _queue_trend(
    history: list[tuple[float, int]],
    collected_at: float,
    current_backlog: int | None,
    config: PolicyConfig,
) -> tuple[str, float | None]:
    """Rising/steady/falling from the last recorded backlog sample to this one.

    Returns the trend label and the net accumulation rate (messages/second;
    positive = growing), or ``(unknown, None)`` when there is no previous
    sample or no current reading to compare.
    """
    if not history or current_backlog is None:
        return "unknown", None
    previous_at, previous_backlog = history[-1]
    dt = collected_at - previous_at
    if dt <= 0:
        return "unknown", None
    net_rate = (current_backlog - previous_backlog) / dt
    delta = current_backlog - previous_backlog
    if delta > config.queue_trend_epsilon:
        return "rising", net_rate
    if delta < -config.queue_trend_epsilon:
        return "falling", net_rate
    return "steady", net_rate


def _estimate_drain_seconds(
    backlog: int | None, publish_rate: float | None, net_rate: float | None
) -> float | None:
    """Time to clear the current backlog, guarding division by zero.

    Not a direct read of RabbitMQ's own consumption rate (the parsed field
    set is deliberately limited to ``publish_details.rate``, i.e. arrivals —
    see monitor.py). Instead the *effective* consumption rate is inferred
    from consecutive queue-depth samples:

        consumption ~= arrival_rate - net_accumulation_rate

    When the queue is shrinking, net_rate is negative, so consumption is
    estimated above the arrival rate (consistent with "draining"). When the
    queue is growing and estimated consumption is at or below zero, drain
    time is genuinely unbounded — returned as ``math.inf`` (a guarded
    division, not a raised exception) so callers can compare it against a
    threshold without a special case.
    """
    if backlog is None or publish_rate is None or net_rate is None:
        return None
    consumption_rate = publish_rate - net_rate
    if consumption_rate <= 0:
        return math.inf if backlog > 0 else 0.0
    if backlog <= 0:
        return 0.0
    return backlog / consumption_rate


def _burst_guard(forecast: object, queue: object) -> bool:
    """True when forecast-driven pre-scaling must be suspended.

    Fail-safe by construction: if there *is* a forecast but we cannot confirm
    observed arrivals sit inside its confidence band (missing bound, missing
    observed rate), the guard defaults to **active** — the same "do not trust
    what you cannot verify" stance the stale-metrics rule takes in plan.py.
    No forecast at all means there is nothing for the guard to suspend, so it
    reports inactive (the forecast rule in plan.py never fires anyway).
    """
    if forecast is None or getattr(forecast, "value", None) is None:
        return False
    if getattr(forecast, "guard_tripped", False):
        # The forecaster's own guard: its payload is then the latest
        # observation, inside its own zero-width band by construction.
        return True
    lower = getattr(forecast, "lower", None)
    upper = getattr(forecast, "upper", None)
    rate = getattr(queue, "publish_rate", None) if queue is not None else None
    if lower is None or upper is None or rate is None:
        return True
    return not (lower <= rate <= upper)
