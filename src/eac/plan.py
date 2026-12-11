"""The P in MAPE-K: the pure rule/threshold policy.

Governing docs: docs/design.md#the-entanglement-aware-controller-eac ("Policy
(start simple -> escalate): (1) rule/threshold baseline"), ADR-0004 (mode
switch is a blue/green swap; the EAC only expresses intent, the Operator
renders it) and ADR-0005 (cold start/queueing/processing delay are inside the
published ODTE metric by definition — the lever H4 needs).

Every function in this module is pure: given the same ``(assessments,
knowledge, now)`` it returns the same actions, with no I/O and no clock
reads — ``now`` is always supplied by the caller (loop.py, or a test). This
is what makes the policy exhaustively unit-testable without a cluster.

**Cool-down and the mode-switch interval are enforced by construction**: every
rule that can emit a cool-down-gated action kind checks eligibility (via
``knowledge.state[...].last_action_time``) before returning a candidate, so no
code path can bypass it. :func:`clamp_to_safety_invariants` then enforces the
invariants that depend on config bounds rather than timing — replica
floor/ceiling and never-scale-to-zero-for-latency-critical — as a final,
unconditional pass over whatever a rule proposed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import ClassVar, Mapping, Union

from .analyse import Assessment
from .knowledge import InterfaceState, InterfaceTargets, Knowledge, PolicyConfig

__all__ = [
    "Action",
    "NoAction",
    "SetPlacement",
    "SetReplicas",
    "SetWarmFloor",
    "SwitchMode",
    "clamp_to_safety_invariants",
    "plan",
    "sized_floor",
]


@dataclass(frozen=True)
class SetReplicas:
    interface: str
    target_replicas: int
    reason: str
    kind: ClassVar[str] = "SetReplicas"


@dataclass(frozen=True)
class SetWarmFloor:
    """Keep ``min_scale`` instances of the serverless form warm (ADR-0034).

    Sets ``autoscaling.knative.dev/min-scale`` on the twin's serving Knative
    Revision (ADR-0035), so the floor moves without a new revision; ADR-0034
    patched the template, and each change rolled a revision that started at
    the floor. design.md D2's warm path, which the EAC had no action for:
    without it a serverless twin's only lever was a switch to the
    microservice form.
    """

    interface: str
    min_scale: int
    reason: str
    kind: ClassVar[str] = "SetWarmFloor"


@dataclass(frozen=True)
class SwitchMode:
    """Change ``spec.executionMode``, with the target form sized (ADR-0039 Decision 4).

    ``cutover_replicas`` goes into the same merge patch as the mode, as
    ``spec.cutoverReplicas`` (a fixed contract with operator patch 0009): the
    operator renders it as the target form's floor and gates cutover on that
    many ready replicas instead of ADR-0026's one. Never below 1.
    """

    interface: str
    from_mode: str
    to_mode: str
    reason: str
    cutover_replicas: int = 1
    kind: ClassVar[str] = "SwitchMode"


@dataclass(frozen=True)
class SetPlacement:
    interface: str
    tier: str
    reason: str
    kind: ClassVar[str] = "SetPlacement"


@dataclass(frozen=True)
class NoAction:
    interface: str
    reason: str
    kind: ClassVar[str] = "NoAction"


Action = Union[SetReplicas, SetWarmFloor, SwitchMode, SetPlacement, NoAction]

# The floor-setting kinds: one per mode, never two in one tick.
_FLOOR_KINDS = (SetReplicas, SetWarmFloor)


def sized_floor(arrival_rate: float | None, capacity_hz: float | None, rho: float) -> int | None:
    """``ceil(arrivals / (capacity_hz x rho*))`` (ADR-0038 Decision 3, ADR-0039 Decision 2).

    Every floor the controller sets, and the release guard, uses this one
    value, so a floor is sized and released at the same utilisation target.
    ``None`` when either input is unknown: the caller then falls back to its
    stepwise or ADR-0026 behaviour and says so.
    """
    if arrival_rate is None or capacity_hz is None:
        return None
    if arrival_rate <= 0:
        return 0
    return math.ceil(arrival_rate / (capacity_hz * rho))


def plan(assessments: Mapping[str, Assessment], knowledge: Knowledge, now: float) -> list[Action]:
    """Turn one tick's assessments into an ordered list of actions.

    Interfaces are visited in sorted order so output is deterministic and
    trivially diff-able in tests and logs. Every declared interface gets
    exactly one entry per action kind that triggers, or a single
    :class:`NoAction` if nothing did.
    """
    actions: list[Action] = []
    for interface in sorted(knowledge.targets):
        targets = knowledge.targets[interface]
        state = knowledge.state[interface]
        config = knowledge.config
        assessment = assessments.get(interface)

        if assessment is None or assessment.stale:
            reason = assessment.stale_reason if assessment is not None else "no assessment available"
            actions.append(
                NoAction(interface, f"stale metrics ({reason}); holding current state (fail-safe)")
            )
            continue

        candidates: list[Action] = []

        scale_action = _rule_scale_out(assessment, targets, state, config, now)
        if scale_action is not None:
            candidates.append(scale_action)

        switch_action = _rule_switch_to_microservice(assessment, targets, state, config, now)
        if switch_action is not None:
            # The switch sizes its own target form (cutover_replicas); a warm
            # floor raised on the form being left would be reset at once.
            if scale_action is not None:
                candidates.remove(scale_action)
            candidates.append(switch_action)

        revert_action = _rule_revert_to_serverless(assessment, targets, state, config, now)
        if revert_action is not None:
            candidates.append(revert_action)

        # The reactive rules take priority over a forecast: only consider
        # proactive pre-scaling when neither already acted this tick
        # (design.md's burst guard is one reason to distrust the forecast;
        # not stacking two SetReplicas or two SwitchMode actions is another).
        if scale_action is None and switch_action is None and revert_action is None:
            forecast_action = _rule_forecast_prescale(assessment, targets, state, config, now)
            if forecast_action is not None:
                candidates.append(forecast_action)

        if scale_action is None and not any(isinstance(a, _FLOOR_KINDS) for a in candidates):
            release_action = _rule_release_floor(assessment, targets, state, config, now)
            if release_action is not None:
                candidates.append(release_action)

        placement_action = _rule_placement_edge(assessment, targets, state, config, now)
        if placement_action is not None:
            candidates.append(placement_action)

        if not candidates and assessment.source_side_breach:
            timeliness = (
                f"{assessment.control_timeliness:.3f}" if assessment.control_timeliness is not None else "unread"
            )
            candidates.append(NoAction(
                interface,
                f"source-side: ODTE {assessment.odte:.3f} below target {targets.odte_target:.3f} with "
                f"timeliness {timeliness} and no backlog; a reliability/availability deficit at the "
                f"source, which no mode or replica change fixes",
            ))
        if not candidates:
            candidates.append(
                NoAction(interface, "no rule triggered (within thresholds, in hysteresis band, or cooling down)")
            )

        actions.extend(clamp_to_safety_invariants(action, targets) for action in candidates)
    return actions


# --------------------------------------------------------------------------- #
# Rules
# --------------------------------------------------------------------------- #


def _cooldown_ok(state: InterfaceState, kind: str, now: float, cooldown_seconds: float) -> bool:
    last = state.last_action_time(kind)
    return last is None or (now - last) >= cooldown_seconds


def _rule_scale_out(
    assessment: Assessment,
    targets: InterfaceTargets,
    state: InterfaceState,
    config: PolicyConfig,
    now: float,
) -> SetReplicas | SetWarmFloor | None:
    """Scale out on an ODTE breach, or a rising queue with a long estimated drain.

    Each form gets its own floor (ADR-0034): a microservice interface raises
    the KEDA replica floor, a serverless one raises its Knative warm floor.
    The serverless branch was missing until 05/10/2026: the only response a
    serverless twin had to a breach was a switch to the microservice form,
    which reacts more slowly to a burst (KEDA polls the queue; Knative's
    autoscaler sees every request).

    docs/design.md: "if ODTE < target or queue rising -> scale out / pre-warm".
    ``odte_breaching`` already excludes the hysteresis band (analyse.py), so a
    value hovering at the target never trips this rule.

    ``SetReplicas`` stays microservice-only: it patches the KEDA
    ``ScaledObject``, which does not exist for a serverless interface (FOUND
    AND FIXED 11/09/2026: firing it there was the root cause of a real 404,
    docs/bring-up-log.md). A serverless interface gets ``SetWarmFloor``,
    which patches the Twin Interface, and Knative's own autoscaler still
    scales above that floor.
    """
    if state.mode not in ("microservice", "serverless"):
        return None
    kind = SetReplicas.kind if state.mode == "microservice" else SetWarmFloor.kind
    if not _cooldown_ok(state, kind, now, config.replica_cooldown_seconds):
        return None
    # A platform-side breach only (05/10/2026): a silent device lowers ODTE
    # through reliability, and another replica cannot help it.
    trigger_odte = assessment.platform_breaching
    trigger_queue = (
        assessment.queue_trend == "rising"
        and assessment.estimated_drain_seconds is not None
        and assessment.estimated_drain_seconds > config.drain_time_threshold_seconds
    )
    if not (trigger_odte or trigger_queue):
        return None
    current = state.replicas if state.mode == "microservice" else state.warm_floor
    # ADR-0039 Decision 2: at least one step, and at least the floor the
    # arrivals need at rho*, so a breach is not answered one replica a minute.
    sized = sized_floor(assessment.arrival_rate, targets.capacity_hz, config.target_utilisation)
    target = min(max(current + config.scale_step, sized or 0), targets.max_replicas)
    if target <= current:
        return None  # already at (or above) the ceiling; nothing this rule can do

    reasons = []
    if trigger_odte:
        reasons.append(_platform_breach_text(assessment, targets, config))
    if trigger_queue:
        drain = assessment.estimated_drain_seconds
        drain_text = "inf" if drain is not None and math.isinf(drain) else f"{drain:.0f}"
        reasons.append(
            f"queue depth rising, estimated drain {drain_text}s exceeds threshold "
            f"{config.drain_time_threshold_seconds:.0f}s"
        )
    if state.mode == "serverless":
        return SetWarmFloor(
            interface=targets.interface, min_scale=target, reason="; ".join(reasons) + "; raising the warm floor"
        )
    return SetReplicas(interface=targets.interface, target_replicas=target, reason="; ".join(reasons))


def _rule_switch_to_microservice(
    assessment: Assessment,
    targets: InterfaceTargets,
    state: InterfaceState,
    config: PolicyConfig,
    now: float,
) -> SwitchMode | None:
    """Switch serverless -> microservice only when serverless is exhausted (ADR-0039 Decision 3).

    Two triggers:

    - a latency-critical interface (cold starts count against ODTE's o_i,
      ADR-0005 Eq. 2), unchanged and unused in campaign 4;
    - the serverless form observed EXHAUSTED (ready pods at maxScale, a twin
      pod unschedulable, or the namespace quota unable to admit another twin
      pod) while the twin is BEHIND (control timeliness below target minus
      the band, or the backlog rising), both continuously for
      ``switch_sustain_seconds`` (two control periods).

    ADR-0034's steady-load trigger (arrivals above one replica's capacity for
    600 s) and its "warm floor at its ceiling" breach trigger are removed:
    the analytic model says the execution form helps only when serverless
    cannot be given the pods it needs, and campaign 3's load-only switch made
    every outcome worse. An exhaustion input that is unavailable is never
    exhaustion (analyse._serverless_exhausted), so missing data cannot switch.
    """
    if state.mode != "serverless" or "microservice" not in targets.allowed_modes:
        return None
    if not _cooldown_ok(state, SwitchMode.kind, now, config.mode_switch_min_interval_seconds):
        return None

    reasons: list[str] = []
    if targets.latency_critical:
        reasons.append("latency-critical interface (cold starts count against ODTE's o_i, ADR-0005 Eq. 2)")
    since = state.exhausted_behind_since
    if (assessment.serverless_exhausted and assessment.behind and since is not None
            and (now - since) >= config.switch_sustain_seconds):
        reasons.append(
            f"serverless exhausted ({assessment.exhaustion_reason}) and behind ({assessment.behind_reason}) "
            f"for {now - since:.0f}s (>= {config.switch_sustain_seconds:.0f}s)"
        )
    if not reasons:
        return None
    floor, floor_text = _cutover_floor(assessment, targets, config, "microservice")
    return SwitchMode(
        interface=targets.interface,
        from_mode="serverless",
        to_mode="microservice",
        reason="; ".join(reasons) + f"; {floor_text}",
        cutover_replicas=floor,
    )


def _cutover_floor(
    assessment: Assessment, targets: InterfaceTargets, config: PolicyConfig, to_mode: str
) -> tuple[int, str]:
    """The target form's size before cutover (ADR-0039 Decision 4).

    Decision 2's value, never below 1 (cutover needs a ready replica,
    ADR-0026), and within the target form's ceiling: ``max_replicas`` for the
    microservice form, Knative's ``maxScale`` for the serverless form.
    Without a measured capacity or arrival rate it is ADR-0026's 1.
    """
    sized = sized_floor(assessment.arrival_rate, targets.capacity_hz, config.target_utilisation)
    if to_mode == "microservice":
        low, high = max(1, targets.min_replicas), targets.max_replicas
    else:
        low, high = 1, targets.serverless_max_scale
    if sized is None:
        return low, f"cutover floor {low} (no measured capacity or arrival rate)"
    floor = min(max(sized, low), high)
    return floor, (
        f"cutover floor {floor} = ceil({assessment.arrival_rate:.1f}/s / ({targets.capacity_hz:.1f}/s x "
        f"{config.target_utilisation:.2f}))"
    )


def _rule_revert_to_serverless(
    assessment: Assessment,
    targets: InterfaceTargets,
    state: InterfaceState,
    config: PolicyConfig,
    now: float,
) -> SwitchMode | None:
    """Revert microservice -> serverless once comfortable for an asymmetric dwell time.

    docs/design.md: "if load low and ODTE comfortable -> scale to zero /
    revert to serverless to save energy" (H5). The dwell time is deliberately
    much longer than the sustained-breach window that triggers the opposite
    switch (``revert_dwell_seconds`` defaults to 1800s vs 300s) — reverting
    too eagerly would flap the mode switch on every quiet minute.
    """
    if state.mode != "microservice":
        return None
    if targets.latency_critical:
        return None  # rule above would immediately switch it back
    if "serverless" not in targets.allowed_modes:
        return None
    if not _cooldown_ok(state, SwitchMode.kind, now, config.mode_switch_min_interval_seconds):
        return None
    if state.comfortable_since is None:
        return None
    dwell = now - state.comfortable_since
    if dwell < config.revert_dwell_seconds:
        return None
    floor, floor_text = _cutover_floor(assessment, targets, config, "serverless")
    return SwitchMode(
        interface=targets.interface,
        from_mode="microservice",
        to_mode="serverless",
        reason=(
            f"backlog and ODTE headroom comfortable for {dwell:.0f}s >= revert dwell "
            f"{config.revert_dwell_seconds:.0f}s (H5 energy saving); {floor_text}"
        ),
        cutover_replicas=floor,
    )


def _rule_forecast_prescale(
    assessment: Assessment,
    targets: InterfaceTargets,
    state: InterfaceState,
    config: PolicyConfig,
    now: float,
) -> SetReplicas | SetWarmFloor | None:
    """Act ahead of forecast load, unless the burst guard is tripped.

    docs/design.md's burst guard: "whenever observed arrivals leave the
    forecast's confidence band, forecast-driven pre-scaling is suspended in
    favour of the reactive queue-depth floor." ``assessment.burst_guard_active``
    already encodes that (and fails safe when there isn't enough data to
    confirm the observed rate sits inside the band — see analyse.py).

    With a per-interface ``capacity_hz`` the rule sizes the need as
    ceil(forecast / capacity_hz) replicas. A serverless interface raises its
    warm floor to the need ahead of the load (ADR-0034: design.md D2's
    pre-warming). Until 05/10/2026 it switched to microservice instead, and
    the rehearsal showed that form reacting to a burst more slowly than the
    serverless form it replaced. A microservice interface raises its replica
    floor to the need. Without ``capacity_hz`` the rule falls back to the
    global ``forecast_prescale_threshold`` and one ``scale_step``.

    Gated by ``config.forecast_enabled`` before anything else, so the
    `ours-rule` arm is a declared configuration rather than a consequence
    of the forecaster not being deployed.
    """
    if not config.forecast_enabled:
        # The `ours-rule` arm. Declared, not inferred from whether a
        # forecaster happens to be reachable -- see PolicyConfig.forecast_enabled.
        return None
    if assessment.burst_guard_active:
        return None
    forecast = assessment.forecast_value
    if forecast is None:
        return None
    horizon = assessment.forecast_horizon_seconds
    if horizon is not None and horizon > config.forecast_prescale_max_horizon_seconds:
        return None
    rho = config.target_utilisation
    if targets.capacity_hz is not None:
        needed = max(1, math.ceil(forecast / (targets.capacity_hz * rho)))
        basis = (f"forecast {forecast:.1f}/s needs {needed} replica(s) at {targets.capacity_hz:.1f}/s each "
                 f"and rho* {rho:.2f}")
    else:
        if forecast < config.forecast_prescale_threshold:
            return None
        needed = state.replicas + config.scale_step
        basis = f"forecast {forecast:.1f}/s exceeds pre-scale threshold {config.forecast_prescale_threshold:.1f}/s"
    needed = min(needed, targets.max_replicas)
    horizon_text = f"{horizon:.0f}s" if horizon is not None else "unknown horizon"

    if state.mode == "serverless":
        if targets.capacity_hz is not None:
            # No max(1, ...) here: that floor is the microservice form's. A
            # zero forecast warms nothing, so a quiet twin still scales to
            # zero (FOUND 05/10/2026 on deploying ADR-0034: a 0.0/s forecast
            # warmed one instance).
            needed = min(math.ceil(forecast / (targets.capacity_hz * rho)), targets.max_replicas) if forecast > 0 else 0
        if needed <= state.warm_floor:
            return None
        if not _cooldown_ok(state, SetWarmFloor.kind, now, config.replica_cooldown_seconds):
            return None
        return SetWarmFloor(
            interface=targets.interface,
            min_scale=needed,
            reason=f"{basis} within {horizon_text}; warming ahead of the load (burst guard inactive)",
        )
    if state.mode != "microservice" or needed <= state.replicas:
        return None
    if not _cooldown_ok(state, SetReplicas.kind, now, config.replica_cooldown_seconds):
        return None
    return SetReplicas(
        interface=targets.interface,
        target_replicas=needed,
        reason=f"{basis} within {horizon_text}; raising the replica floor (burst guard inactive)",
    )


def _rule_release_floor(
    assessment: Assessment,
    targets: InterfaceTargets,
    state: InterfaceState,
    config: PolicyConfig,
    now: float,
) -> SetReplicas | SetWarmFloor | None:
    """Lower a floor the controller raised, one step, once comfortable.

    Comfort reads the backlog (ready + unacknowledged, ADR-0039 Decision 1).

    SetReplicas sets only KEDA's minReplicaCount (execute.py), so KEDA keeps
    scaling above the floor; this is the floor's way back down. Campaign 1's
    controller had none, so floors could only ratchet up (05/10/2026). A
    floor the forecast still needs is kept, and so is a floor the observed
    arrivals still need (ADR-0037). The serverless warm floor is
    released the same way, down to 0 (scale to zero; ADR-0034).
    """
    if state.mode == "microservice":
        current, base, kind = state.replicas, targets.min_replicas, SetReplicas.kind
    elif state.mode == "serverless":
        current, base, kind = state.warm_floor, (1 if targets.latency_critical else 0), SetWarmFloor.kind
    else:
        return None
    if current <= base:
        return None
    if not assessment.comfortable or state.comfortable_since is None:
        return None
    if (now - state.comfortable_since) < config.replica_release_dwell_seconds:
        return None
    if not _cooldown_ok(state, kind, now, config.replica_cooldown_seconds):
        return None
    if config.forecast_enabled and assessment.forecast_value is not None and not assessment.burst_guard_active:
        forecast_need = sized_floor(assessment.forecast_value, targets.capacity_hz, config.target_utilisation)
        if forecast_need is not None and forecast_need >= current:
            return None
    target = max(base, current - config.scale_step)
    # ADR-0037: a floor the observed arrivals still need is kept. "Comfortable"
    # (queue short, ODTE at target) holds *because* the raised floor is
    # serving the load, so without this guard the floor was released mid
    # overload and the breach came straight back: three raise/release cycles
    # per run in the 03/11/2026 controller pilot. ADR-0039 Decision 2: the
    # need is sized at rho*, the same value that sized the floor, so a floor
    # is no longer released to 100% utilisation (findings item 4).
    need = sized_floor(assessment.arrival_rate, targets.capacity_hz, config.target_utilisation)
    if need is not None and need > target:
        return None
    dwell_text = (
        f"comfortable for {now - state.comfortable_since:.0f}s >= release dwell "
        f"{config.replica_release_dwell_seconds:.0f}s"
    )
    if kind == SetWarmFloor.kind:
        return SetWarmFloor(interface=targets.interface, min_scale=target, reason=f"{dwell_text}; lowering the warm floor")
    return SetReplicas(
        interface=targets.interface,
        target_replicas=target,
        reason=f"{dwell_text}; lowering the replica floor",
    )


def _platform_breach_text(assessment: Assessment, targets: InterfaceTargets, config: PolicyConfig) -> str:
    if assessment.timeliness_breaching and assessment.control_timeliness is not None:
        return (
            f"timeliness {assessment.control_timeliness:.3f} below target {targets.odte_target:.3f} "
            f"(hysteresis band {config.hysteresis_band:.3f})"
        )
    odte = f"{assessment.odte:.3f}" if assessment.odte is not None else "unread"
    return f"ODTE {odte} below target {targets.odte_target:.3f} with the queue backlogged"


def _rule_placement_edge(
    assessment: Assessment,
    targets: InterfaceTargets,
    state: InterfaceState,
    config: PolicyConfig,
    now: float,
) -> SetPlacement | None:
    """Move a latency-critical, below-target interface to the edge tier.

    A scaled-back D3 action (docs/design.md: "cloud-to-edge placement action
    (emulated)"), gated behind ``config.placement_enabled`` so it is inert
    unless explicitly turned on for a deployment/experiment.
    """
    if not config.placement_enabled or not targets.latency_critical:
        return None
    if not assessment.odte_breaching:
        return None
    if state.tier == "edge":
        return None
    if not _cooldown_ok(state, SetPlacement.kind, now, config.placement_cooldown_seconds):
        return None
    return SetPlacement(
        interface=targets.interface,
        tier="edge",
        reason=f"latency-critical interface below ODTE target {targets.odte_target:.3f}; edge placement (D3)",
    )


# --------------------------------------------------------------------------- #
# Safety invariants (last, unconditional)
# --------------------------------------------------------------------------- #


def clamp_to_safety_invariants(action: Action, targets: InterfaceTargets) -> Action:
    """Enforce the config-bound safety invariants on one action.

    Replica actions are clamped to ``[min_replicas, max_replicas]`` and, for
    a latency-critical interface, floored at 1 regardless of ``min_replicas``
    — a latency-critical twin must never be left at zero instances. A warm
    floor is clamped to ``[0, max_replicas]`` (1 for latency-critical). Every
    other action kind passes through unchanged (cool-down and the
    mode-switch interval are enforced earlier, at the point each rule decides
    whether to fire — see the module docstring).
    """
    if isinstance(action, SetWarmFloor):
        floor = 1 if targets.latency_critical else 0
        clamped_scale = min(max(action.min_scale, floor), targets.max_replicas)
        if clamped_scale == action.min_scale:
            return action
        return SetWarmFloor(
            interface=action.interface,
            min_scale=clamped_scale,
            reason=f"{action.reason} [clamped to warm-floor bounds {floor}-{targets.max_replicas}]",
        )
    if not isinstance(action, SetReplicas):
        return action
    clamped = min(max(action.target_replicas, targets.min_replicas), targets.max_replicas)
    if targets.latency_critical:
        clamped = max(clamped, 1)
    if clamped == action.target_replicas:
        return action
    return SetReplicas(
        interface=action.interface,
        target_replicas=clamped,
        reason=f"{action.reason} [clamped to safety bounds {targets.min_replicas}-{targets.max_replicas}]",
    )
