"""Exhaustive tests for the pure policy core: knowledge.py + analyse.py + plan.py.

No I/O, no real clock, no monitor.py/loop.py involved — every test builds a
:class:`Knowledge` directly (or via :meth:`Knowledge.from_config`) and an
:class:`~eac.analyse.Assessment` by hand, then calls :func:`eac.plan.plan`
with an explicit ``now``. This is what "the policy core must be pure and
deterministic" (docs/design.md) buys: every rule is testable in isolation.
"""

from __future__ import annotations

import math

import pytest

from eac.analyse import Assessment
from eac.knowledge import InterfaceState, InterfaceTargets, Knowledge, KnowledgeError, PolicyConfig
from eac.plan import (
    NoAction,
    SetPlacement,
    SetReplicas,
    SetWarmFloor,
    SwitchMode,
    clamp_to_safety_invariants,
    plan,
)

IFACE = "air-quality-sensor"


def make_targets(**overrides: object) -> InterfaceTargets:
    defaults: dict[str, object] = dict(
        interface=IFACE,
        odte_target=0.95,
        desired_timeliness_td=10.0,
        min_replicas=1,
        max_replicas=5,
        latency_critical=False,
        allowed_modes=frozenset({"serverless", "microservice"}),
        queue_name="aq.dispatch",
    )
    defaults.update(overrides)
    return InterfaceTargets(**defaults)


def make_knowledge(
    targets: InterfaceTargets | None = None,
    state: InterfaceState | None = None,
    config: PolicyConfig | None = None,
) -> Knowledge:
    targets = targets or make_targets()
    return Knowledge(
        targets={targets.interface: targets},
        graph={targets.interface: []},
        state={targets.interface: state or InterfaceState(mode="serverless", replicas=targets.min_replicas)},
        config=config or PolicyConfig(),
    )


def make_assessment(**overrides: object) -> Assessment:
    defaults: dict[str, object] = dict(
        interface=IFACE,
        stale=False,
        stale_reason=None,
        odte=0.97,
        odte_error=-0.02,
        odte_breaching=False,
        odte_comfortable=True,
        queue_ready=5,
        queue_trend="steady",
        estimated_drain_seconds=None,
        load_high=False,
        forecast_value=None,
        forecast_horizon_seconds=None,
        burst_guard_active=False,
        comfortable=True,
    )
    defaults.update(overrides)
    return Assessment(**defaults)


def only_action(actions: list, interface: str = IFACE):
    matching = [a for a in actions if a.interface == interface]
    assert len(matching) == 1, matching
    return matching[0]


# --------------------------------------------------------------------------- #
# Knowledge / config validation
# --------------------------------------------------------------------------- #


def test_from_config_builds_targets_and_seeds_state() -> None:
    kn = Knowledge.from_config(
        {
            "interfaces": {
                IFACE: {
                    "odte_target": 0.9,
                    "desired_timeliness_td": 5.0,
                    "min_replicas": 2,
                    "max_replicas": 4,
                    "allowed_modes": ["serverless", "microservice"],
                }
            }
        }
    )
    assert kn.targets[IFACE].min_replicas == 2
    assert kn.state[IFACE].replicas == 2  # seeded from min_replicas
    assert kn.state[IFACE].mode == "serverless"


@pytest.mark.parametrize(
    ("field", "value"),
    [("min_replicas", -1), ("odte_target", 0.0), ("odte_target", 1.5), ("desired_timeliness_td", 0.0)],
)
def test_rejects_out_of_range_values(field: str, value: object) -> None:
    kwargs = dict(
        interface=IFACE, odte_target=0.9, desired_timeliness_td=5.0, min_replicas=1, max_replicas=3
    )
    kwargs[field] = value
    with pytest.raises(KnowledgeError):
        InterfaceTargets(**kwargs)


def test_rejects_min_greater_than_max() -> None:
    with pytest.raises(KnowledgeError):
        InterfaceTargets(
            interface=IFACE, odte_target=0.9, desired_timeliness_td=5.0, min_replicas=5, max_replicas=2
        )


def test_rejects_latency_critical_without_microservice_allowed() -> None:
    with pytest.raises(KnowledgeError):
        InterfaceTargets(
            interface=IFACE,
            odte_target=0.9,
            desired_timeliness_td=5.0,
            min_replicas=1,
            max_replicas=3,
            latency_critical=True,
            allowed_modes=frozenset({"serverless"}),
        )


def test_from_config_rejects_unknown_policy_key() -> None:
    with pytest.raises(KnowledgeError):
        Knowledge.from_config(
            {
                "interfaces": {IFACE: {"odte_target": 0.9, "desired_timeliness_td": 5.0, "min_replicas": 1, "max_replicas": 3}},
                "policy": {"not_a_real_field": 1},
            }
        )


def test_from_config_rejects_graph_referencing_unknown_interface() -> None:
    with pytest.raises(KnowledgeError):
        Knowledge.from_config(
            {
                "interfaces": {IFACE: {"odte_target": 0.9, "desired_timeliness_td": 5.0, "min_replicas": 1, "max_replicas": 3}},
                "graph": {"not-declared": ["x"]},
            }
        )


# --------------------------------------------------------------------------- #
# Scale-out on ODTE breach
# --------------------------------------------------------------------------- #


def test_scale_out_on_odte_breach() -> None:
    kn = make_knowledge(state=InterfaceState(mode="microservice", replicas=1))
    assessment = make_assessment(odte=0.80, odte_breaching=True, odte_comfortable=False, platform_breaching=True)
    action = only_action(plan({IFACE: assessment}, kn, now=1000.0))
    assert isinstance(action, SetReplicas)
    assert action.target_replicas == kn.state[IFACE].replicas + 1
    assert "ODTE" in action.reason


def test_scale_out_on_rising_queue_with_long_drain_time() -> None:
    kn = make_knowledge(state=InterfaceState(mode="microservice", replicas=1))
    config = kn.config
    assessment = make_assessment(
        queue_trend="rising", estimated_drain_seconds=config.drain_time_threshold_seconds + 1.0
    )
    action = only_action(plan({IFACE: assessment}, kn, now=1000.0))
    assert isinstance(action, SetReplicas)
    assert "drain" in action.reason


def test_no_scale_out_when_rising_but_drain_time_under_threshold() -> None:
    kn = make_knowledge()
    config = kn.config
    assessment = make_assessment(
        queue_trend="rising", estimated_drain_seconds=config.drain_time_threshold_seconds - 1.0
    )
    action = only_action(plan({IFACE: assessment}, kn, now=1000.0))
    assert isinstance(action, NoAction)


def test_scale_out_stops_at_max_replicas() -> None:
    targets = make_targets(max_replicas=2)
    state = InterfaceState(mode="microservice", replicas=2)
    kn = make_knowledge(targets=targets, state=state)
    assessment = make_assessment(odte=0.5, odte_breaching=True, platform_breaching=True)
    action = only_action(plan({IFACE: assessment}, kn, now=1000.0))
    assert isinstance(action, NoAction)  # already at ceiling; no candidate fires


def test_no_scale_out_on_serverless_interface_even_under_breach() -> None:
    """FOUND AND FIXED 11/09/2026: _rule_scale_out used to fire regardless of
    state.mode, producing a SetReplicas action that patches a KEDA
    ScaledObject that does not exist for a serverless-mode interface --
    confirmed live as the root cause of a real 404 (docs/bring-up-log.md).
    A serverless interface's own lever for a real ODTE problem is a mode
    switch (_rule_switch_to_microservice), not a replica patch nothing can
    apply to.
    """
    kn = make_knowledge(state=InterfaceState(mode="serverless", replicas=1))
    assessment = make_assessment(odte=0.1, odte_breaching=True, odte_comfortable=False)
    actions = plan({IFACE: assessment}, kn, now=1000.0)
    assert not any(isinstance(a, SetReplicas) for a in actions)


def test_serverless_breach_raises_the_warm_floor_not_the_replica_floor() -> None:
    """ADR-0034: a platform-side breach on a serverless interface raises its
    Knative warm floor one step (design.md D2's warm path). Before it, the
    only lever was a switch to the microservice form, which the 05/10/2026
    rehearsal showed reacting to a burst more slowly."""
    kn = make_knowledge(state=InterfaceState(mode="serverless", replicas=1))
    assessment = make_assessment(odte=0.1, odte_breaching=True, odte_comfortable=False, platform_breaching=True)
    action = only_action(plan({IFACE: assessment}, kn, now=1000.0))
    assert isinstance(action, SetWarmFloor) and action.min_scale == 1
    kn.record_action(action, 1000.0)
    assert kn.state[IFACE].warm_floor == 1

    soon = only_action(plan({IFACE: assessment}, kn, now=1000.0 + kn.config.replica_cooldown_seconds - 1.0))
    assert isinstance(soon, NoAction)
    later = only_action(plan({IFACE: assessment}, kn, now=1000.0 + kn.config.replica_cooldown_seconds + 1.0))
    assert isinstance(later, SetWarmFloor) and later.min_scale == 2


# --------------------------------------------------------------------------- #
# Hysteresis
# --------------------------------------------------------------------------- #


def test_no_action_inside_hysteresis_band() -> None:
    kn = make_knowledge()
    band = kn.config.hysteresis_band
    target = kn.targets[IFACE].odte_target
    # Just inside the band on either side of target.
    for odte in (target - band / 2, target, target + band / 2):
        assessment = make_assessment(odte=odte, odte_breaching=False, odte_comfortable=False)
        action = only_action(plan({IFACE: assessment}, kn, now=1000.0))
        assert isinstance(action, NoAction), (odte, action)


# --------------------------------------------------------------------------- #
# Cool-down suppression
# --------------------------------------------------------------------------- #


def test_cooldown_suppresses_repeat_scale_out() -> None:
    kn = make_knowledge(state=InterfaceState(mode="microservice", replicas=1))
    assessment = make_assessment(odte=0.5, odte_breaching=True, platform_breaching=True)
    now = 1000.0
    first = only_action(plan({IFACE: assessment}, kn, now=now))
    assert isinstance(first, SetReplicas)
    kn.record_action(first, now)

    soon = now + kn.config.replica_cooldown_seconds - 1.0
    second = only_action(plan({IFACE: assessment}, kn, now=soon))
    assert isinstance(second, NoAction)

    later = now + kn.config.replica_cooldown_seconds + 1.0
    third = only_action(plan({IFACE: assessment}, kn, now=later))
    assert isinstance(third, SetReplicas)


# --------------------------------------------------------------------------- #
# Sustained-breach mode switch
# --------------------------------------------------------------------------- #


def test_sustained_breach_does_not_switch_while_the_warm_path_has_room() -> None:
    """ADR-0034: a sustained breach alone no longer switches; the warm floor
    is raised instead."""
    kn = make_knowledge()
    now = 10_000.0
    kn.state[IFACE].breach_since = now - kn.config.sustained_breach_seconds - 1.0
    assessment = make_assessment(odte=0.5, odte_breaching=True, platform_breaching=True)
    actions = plan({IFACE: assessment}, kn, now=now)
    assert not any(isinstance(a, SwitchMode) for a in actions)
    assert any(isinstance(a, SetWarmFloor) for a in actions)


def test_a_sustained_breach_with_the_warm_floor_at_its_ceiling_no_longer_switches() -> None:
    """ADR-0039 Decision 3 removed ADR-0034's "warm floor at its ceiling"
    condition (it switched about 10 minutes late, findings item 6). A breach
    without observed exhaustion switches nothing. Was: a switch here."""
    kn = make_knowledge()
    now = 10_000.0
    kn.state[IFACE].breach_since = now - kn.config.sustained_breach_seconds - 1.0
    kn.state[IFACE].warm_floor = kn.targets[IFACE].max_replicas
    assessment = make_assessment(odte=0.5, odte_breaching=True, platform_breaching=True)
    assert not any(isinstance(a, SwitchMode) for a in plan({IFACE: assessment}, kn, now=now))


def test_breach_not_yet_sustained_does_not_switch_mode() -> None:
    kn = make_knowledge()
    now = 10_000.0
    kn.state[IFACE].breach_since = now - kn.config.sustained_breach_seconds + 1.0
    assessment = make_assessment(odte=0.5, odte_breaching=True)
    actions = plan({IFACE: assessment}, kn, now=now)
    assert not any(isinstance(a, SwitchMode) for a in actions)


def test_latency_critical_switches_to_microservice_immediately() -> None:
    targets = make_targets(latency_critical=True)
    kn = make_knowledge(targets=targets)
    assessment = make_assessment()  # nothing else wrong
    actions = plan({IFACE: assessment}, kn, now=1000.0)
    switches = [a for a in actions if isinstance(a, SwitchMode)]
    assert len(switches) == 1
    assert switches[0].to_mode == "microservice"
    assert "latency-critical" in switches[0].reason


def test_no_switch_on_load_alone() -> None:
    """ADR-0039 Decision 3 removed ADR-0034's steady-load trigger: campaign
    3 switched on arrivals above one replica's capacity, whether or not the
    twin was behind, and every outcome got worse. Was: a switch here."""
    targets = make_targets(capacity_hz=15.0)
    kn = make_knowledge(targets=targets)
    now = 10_000.0
    kn.state[IFACE].steady_load_since = now - kn.config.steady_load_seconds - 1.0
    assessment = make_assessment(arrival_rate=40.0, steady_load=True)
    assert not any(isinstance(a, SwitchMode) for a in plan({IFACE: assessment}, kn, now=now))


def test_a_burst_shorter_than_the_steady_load_window_does_not_switch() -> None:
    """A burst's hold (90 s in smart-city-1n-capacity-burst) is far shorter
    than steady_load_seconds, so a burst alone never moves a twin."""
    targets = make_targets(capacity_hz=15.0)
    kn = make_knowledge(targets=targets)
    now = 10_000.0
    kn.state[IFACE].steady_load_since = now - 90.0
    assessment = make_assessment(arrival_rate=58.8, steady_load=True)
    assert not any(isinstance(a, SwitchMode) for a in plan({IFACE: assessment}, kn, now=now))


# --------------------------------------------------------------------------- #
# Asymmetric revert dwell time (H5)
# --------------------------------------------------------------------------- #


def test_short_comfortable_period_does_not_revert() -> None:
    kn = make_knowledge(state=InterfaceState(mode="microservice", replicas=1))
    now = 100_000.0
    kn.state[IFACE].comfortable_since = now - (kn.config.revert_dwell_seconds / 2)
    assessment = make_assessment(comfortable=True)
    actions = plan({IFACE: assessment}, kn, now=now)
    assert not any(isinstance(a, SwitchMode) for a in actions)


def test_long_comfortable_period_reverts_to_serverless() -> None:
    kn = make_knowledge(state=InterfaceState(mode="microservice", replicas=1))
    now = 100_000.0
    kn.state[IFACE].comfortable_since = now - kn.config.revert_dwell_seconds - 1.0
    assessment = make_assessment(comfortable=True)
    actions = plan({IFACE: assessment}, kn, now=now)
    switches = [a for a in actions if isinstance(a, SwitchMode)]
    assert len(switches) == 1
    assert switches[0].to_mode == "serverless"
    assert "H5" in switches[0].reason


def test_revert_dwell_is_much_longer_than_sustained_breach_window() -> None:
    # The asymmetry is the point: reverting must be much more conservative
    # than switching to microservice, or the mode would flap on every quiet
    # minute (docs/design.md; see the flapping-bound test below).
    config = PolicyConfig()
    assert config.revert_dwell_seconds >= 3 * config.sustained_breach_seconds


def test_latency_critical_never_reverts() -> None:
    targets = make_targets(latency_critical=True)
    kn = make_knowledge(targets=targets, state=InterfaceState(mode="microservice", replicas=1))
    now = 100_000.0
    kn.state[IFACE].comfortable_since = now - kn.config.revert_dwell_seconds - 1.0
    assessment = make_assessment(comfortable=True)
    actions = plan({IFACE: assessment}, kn, now=now)
    assert not any(isinstance(a, SwitchMode) and a.to_mode == "serverless" for a in actions)


# --------------------------------------------------------------------------- #
# Burst guard
# --------------------------------------------------------------------------- #


def test_burst_guard_suppresses_forecast_prescale_but_reactive_floor_still_acts() -> None:
    kn = make_knowledge(state=InterfaceState(mode="microservice", replicas=1))
    config = kn.config
    # Reactive queue-depth floor trips (rising, long drain) AND the forecast
    # would also want to pre-scale — but the guard is active, so only the
    # reactive rule's SetReplicas should appear (never two stacked actions).
    assessment = make_assessment(
        queue_trend="rising",
        estimated_drain_seconds=config.drain_time_threshold_seconds + 10.0,
        forecast_value=config.forecast_prescale_threshold + 100.0,
        forecast_horizon_seconds=10.0,
        burst_guard_active=True,
    )
    actions = [a for a in plan({IFACE: assessment}, kn, now=1000.0) if a.interface == IFACE]
    replica_actions = [a for a in actions if isinstance(a, SetReplicas)]
    assert len(replica_actions) == 1
    assert "drain" in replica_actions[0].reason
    assert "forecast" not in replica_actions[0].reason


def test_burst_guard_active_with_no_reactive_trigger_yields_no_action() -> None:
    kn = make_knowledge()
    config = kn.config
    assessment = make_assessment(
        forecast_value=config.forecast_prescale_threshold + 100.0,
        forecast_horizon_seconds=10.0,
        burst_guard_active=True,
    )
    action = only_action(plan({IFACE: assessment}, kn, now=1000.0))
    assert isinstance(action, NoAction)


def test_forecast_prescale_fires_when_burst_guard_inactive() -> None:
    kn = make_knowledge(state=InterfaceState(mode="microservice", replicas=1))
    config = kn.config
    assessment = make_assessment(
        forecast_value=config.forecast_prescale_threshold + 100.0,
        forecast_horizon_seconds=10.0,
        burst_guard_active=False,
    )
    action = only_action(plan({IFACE: assessment}, kn, now=1000.0))
    assert isinstance(action, SetReplicas)
    assert "forecast" in action.reason


def test_forecast_prescale_ignores_forecast_beyond_max_horizon() -> None:
    kn = make_knowledge()
    config = kn.config
    assessment = make_assessment(
        forecast_value=config.forecast_prescale_threshold + 100.0,
        forecast_horizon_seconds=config.forecast_prescale_max_horizon_seconds + 100.0,
        burst_guard_active=False,
    )
    action = only_action(plan({IFACE: assessment}, kn, now=1000.0))
    assert isinstance(action, NoAction)


# --------------------------------------------------------------------------- #
# Safety floors
# --------------------------------------------------------------------------- #


def test_clamp_enforces_min_replicas() -> None:
    targets = make_targets(min_replicas=2, max_replicas=5)
    action = SetReplicas(interface=IFACE, target_replicas=0, reason="test")
    clamped = clamp_to_safety_invariants(action, targets)
    assert isinstance(clamped, SetReplicas)
    assert clamped.target_replicas == 2


def test_clamp_enforces_max_replicas() -> None:
    targets = make_targets(min_replicas=1, max_replicas=3)
    action = SetReplicas(interface=IFACE, target_replicas=99, reason="test")
    clamped = clamp_to_safety_invariants(action, targets)
    assert clamped.target_replicas == 3


def test_clamp_never_scales_to_zero_for_latency_critical() -> None:
    targets = make_targets(min_replicas=0, max_replicas=3, latency_critical=True)
    action = SetReplicas(interface=IFACE, target_replicas=0, reason="test")
    clamped = clamp_to_safety_invariants(action, targets)
    assert clamped.target_replicas == 1


def test_clamp_passes_through_non_replica_actions_unchanged() -> None:
    targets = make_targets()
    action = SwitchMode(interface=IFACE, from_mode="serverless", to_mode="microservice", reason="x")
    assert clamp_to_safety_invariants(action, targets) is action
    no_action = NoAction(interface=IFACE, reason="x")
    assert clamp_to_safety_invariants(no_action, targets) is no_action


def test_placement_edge_behind_config_flag() -> None:
    targets = make_targets(latency_critical=True)
    kn = make_knowledge(targets=targets, config=PolicyConfig(placement_enabled=False))
    assessment = make_assessment(odte=0.5, odte_breaching=True)
    actions = plan({IFACE: assessment}, kn, now=1000.0)
    assert not any(isinstance(a, SetPlacement) for a in actions)


def test_placement_edge_fires_when_enabled_and_below_target() -> None:
    targets = make_targets(latency_critical=True)
    kn = make_knowledge(targets=targets, config=PolicyConfig(placement_enabled=True))
    assessment = make_assessment(odte=0.5, odte_breaching=True)
    actions = plan({IFACE: assessment}, kn, now=1000.0)
    placements = [a for a in actions if isinstance(a, SetPlacement)]
    assert len(placements) == 1
    assert placements[0].tier == "edge"


# --------------------------------------------------------------------------- #
# At most one mode switch per interval
# --------------------------------------------------------------------------- #


def test_at_most_one_mode_switch_per_interval() -> None:
    targets = make_targets(latency_critical=True)
    kn = make_knowledge(targets=targets)
    now = 1000.0
    assessment = make_assessment()
    first = plan({IFACE: assessment}, kn, now=now)
    switch = next(a for a in first if isinstance(a, SwitchMode))
    kn.record_action(switch, now)

    # Still within the interval: even though conditions still call for a
    # switch, none should fire.
    soon = now + kn.config.mode_switch_min_interval_seconds - 1.0
    soon_actions = plan({IFACE: assessment}, kn, now=soon)
    assert not any(isinstance(a, SwitchMode) for a in soon_actions)

    later = now + kn.config.mode_switch_min_interval_seconds + 1.0
    later_actions = plan({IFACE: assessment}, kn, now=later)
    # already microservice, so nothing left to trigger a *second* switch here
    assert kn.state[IFACE].mode == "microservice"
    assert not any(isinstance(a, SwitchMode) for a in later_actions)


# --------------------------------------------------------------------------- #
# Stale metrics -> hold state only
# --------------------------------------------------------------------------- #


def test_stale_metrics_produce_hold_state_only() -> None:
    kn = make_knowledge()
    assessment = make_assessment(stale=True, stale_reason="ODTE sample missing", odte=None, odte_breaching=False)
    action = only_action(plan({IFACE: assessment}, kn, now=1000.0))
    assert isinstance(action, NoAction)
    assert "stale" in action.reason
    assert "fail-safe" in action.reason


def test_missing_assessment_also_holds_state() -> None:
    kn = make_knowledge()
    action = only_action(plan({}, kn, now=1000.0))
    assert isinstance(action, NoAction)


# --------------------------------------------------------------------------- #
# Flapping scenario: action count stays bounded over many iterations
# --------------------------------------------------------------------------- #


def test_flapping_odte_produces_bounded_action_count() -> None:
    """Drive ODTE back and forth across the target every tick for 200 ticks.

    Without cool-down and hysteresis this would fire a SetReplicas roughly
    every other tick (~100 actions). With them, the number of *executed*
    (non-NoAction) actions must stay small and bounded.
    """
    kn = make_knowledge()
    target = kn.targets[IFACE].odte_target
    band = kn.config.hysteresis_band
    now = 0.0
    executed = 0
    for i in range(200):
        now += 5.0  # 5s ticks — much shorter than the 60s replica cool-down
        odte = (target - band * 3) if i % 2 == 0 else (target + band * 3)
        assessment = make_assessment(odte=odte, odte_breaching=odte < target - band, platform_breaching=odte < target - band)
        actions = plan({IFACE: assessment}, kn, now=now)
        for action in actions:
            if not isinstance(action, NoAction):
                executed += 1
                kn.record_action(action, now)

    total_duration = now
    max_possible_without_cooldown = total_duration / 5.0  # one per tick, worst case
    assert executed < max_possible_without_cooldown
    # With a 60s cool-down and 5s ticks, at most ~1 action per 12 ticks.
    assert executed <= math.ceil(total_duration / kn.config.replica_cooldown_seconds) + 1


def test_flapping_stays_at_ceiling_once_maxed_out() -> None:
    targets = make_targets(max_replicas=2)
    kn = make_knowledge(targets=targets, state=InterfaceState(mode="microservice", replicas=targets.min_replicas))
    now = 0.0
    executed = 0
    for i in range(50):
        now += 1000.0  # ticks far apart, so cool-down never suppresses anything
        assessment = make_assessment(odte=0.1, odte_breaching=True, platform_breaching=True)
        actions = plan({IFACE: assessment}, kn, now=now)
        for action in actions:
            if not isinstance(action, NoAction):
                executed += 1
                kn.record_action(action, now)
    # Only enough SetReplicas actions to go from min_replicas to max_replicas.
    assert executed == targets.max_replicas - targets.min_replicas
    assert kn.state[IFACE].replicas == targets.max_replicas


# --------------------------------------------------------------------------- #
# Campaign 2 (05/10/2026): act only on what a platform lever can fix
# --------------------------------------------------------------------------- #

from eac.analyse import assess  # noqa: E402
from eac.knowledge import ActionRecord  # noqa: E402
from eac.monitor import InterfaceObservation, MetricPoint, QueueSample, Snapshot  # noqa: E402


def _assess(*, odte: float | None, control_t: float | None, queue_ready: int | None,
            history: list[tuple[float, int]] | None = None, now: float = 1000.0) -> Assessment:
    kn = make_knowledge(state=InterfaceState(mode="serverless", replicas=1, queue_history=history or []))
    obs = InterfaceObservation(
        interface=IFACE,
        odte=MetricPoint(odte, now) if odte is not None else MetricPoint(None, None),
        control_timeliness=MetricPoint(control_t, now) if control_t is not None else MetricPoint(None, None),
        queue=QueueSample(queue_ready, queue_ready, 0, 5.0) if queue_ready is not None else None,
    )
    return assess(Snapshot(collected_at=now, interfaces={IFACE: obs}), kn)[IFACE]


def test_a_silent_source_is_a_source_side_breach_the_controller_leaves_alone() -> None:
    """Campaign 1's dropout: ODTE fell through reliability while timeliness
    stayed at 1.0. Switching for that adds cost and fixes nothing."""
    a = _assess(odte=0.6, control_t=1.0, queue_ready=0)
    assert a.odte_breaching and not a.platform_breaching and a.source_side_breach
    action = only_action(plan({IFACE: a}, make_knowledge(), now=1000.0))
    assert isinstance(action, NoAction) and action.reason.startswith("source-side:")


def test_late_completions_are_a_platform_breach() -> None:
    a = _assess(odte=0.6, control_t=0.5, queue_ready=0)
    assert a.timeliness_breaching and a.platform_breaching and not a.source_side_breach


def test_a_stuck_twin_with_a_backlog_is_a_platform_breach_without_any_timeliness() -> None:
    """A twin that completes nothing has no timeliness to read; its queue
    still says the platform is at fault."""
    a = _assess(odte=0.0, control_t=None, queue_ready=900)
    assert a.load_high and a.platform_breaching and not a.source_side_breach


def test_forecast_warms_a_serverless_interface_ahead_of_the_load() -> None:
    """ADR-0034: pre-warming, not a switch. Even one replica's worth is
    warmed, since that is what keeps a scaled-to-zero twin out of a cold
    start."""
    targets = make_targets(capacity_hz=15.0, max_replicas=8)
    kn = make_knowledge(targets=targets, config=PolicyConfig(forecast_enabled=True))
    # ADR-0039 Decision 2: sized at rho* 0.70, ceil(50 / (15 x 0.7)) = 5
    # (4 at 100% utilisation before campaign 4).
    a = make_assessment(forecast_value=50.0, forecast_horizon_seconds=60.0)
    action = only_action(plan({IFACE: a}, kn, now=1000.0))
    assert isinstance(action, SetWarmFloor) and action.min_scale == 5
    assert "needs 5 replica(s)" in action.reason
    one_replica = make_assessment(forecast_value=10.0, forecast_horizon_seconds=60.0)
    warmed = only_action(plan({IFACE: one_replica}, kn, now=1000.0))
    assert isinstance(warmed, SetWarmFloor) and warmed.min_scale == 1
    kn.state[IFACE].warm_floor = 5
    assert isinstance(only_action(plan({IFACE: a}, kn, now=1000.0)), NoAction)


def test_a_zero_forecast_warms_nothing() -> None:
    """FOUND 05/10/2026 deploying ADR-0034: max(1, ...) from the microservice
    floor made a 0.0/s forecast warm one instance, so the twin could never
    scale to zero."""
    targets = make_targets(capacity_hz=14.7, max_replicas=10)
    kn = make_knowledge(targets=targets, config=PolicyConfig(forecast_enabled=True))
    quiet = make_assessment(forecast_value=0.0, forecast_horizon_seconds=120.0)
    assert isinstance(only_action(plan({IFACE: quiet}, kn, now=1000.0)), NoAction)


def test_the_burst_guard_suspends_pre_warming_too() -> None:
    targets = make_targets(capacity_hz=15.0, max_replicas=8)
    kn = make_knowledge(targets=targets, config=PolicyConfig(forecast_enabled=True))
    a = make_assessment(forecast_value=50.0, forecast_horizon_seconds=60.0, burst_guard_active=True)
    assert isinstance(only_action(plan({IFACE: a}, kn, now=1000.0)), NoAction)


def test_a_warm_floor_is_released_to_zero_once_comfortable() -> None:
    state = InterfaceState(mode="serverless", replicas=1, warm_floor=2, comfortable_since=0.0)
    kn = make_knowledge(state=state, config=PolicyConfig(forecast_enabled=False))
    assert isinstance(only_action(plan({IFACE: make_assessment()}, kn, now=60.0)), NoAction)
    first = only_action(plan({IFACE: make_assessment()}, kn, now=200.0))
    assert isinstance(first, SetWarmFloor) and first.min_scale == 1
    kn.record_action(first, 200.0)
    second = only_action(plan({IFACE: make_assessment()}, kn, now=200.0 + kn.config.replica_cooldown_seconds + 1))
    assert isinstance(second, SetWarmFloor) and second.min_scale == 0


def test_a_latency_critical_warm_floor_never_drops_below_one() -> None:
    targets = make_targets(latency_critical=True)
    assert clamp_to_safety_invariants(SetWarmFloor(IFACE, 0, "x"), targets).min_scale == 1
    assert clamp_to_safety_invariants(SetWarmFloor(IFACE, 99, "x"), targets).min_scale == targets.max_replicas


def test_a_mode_switch_sets_the_target_forms_floor_to_its_cutover_replicas() -> None:
    """ADR-0035: the old form's floor carries over to neither form. ADR-0039
    Decision 4: the operator renders the switch's cutover_replicas as the
    new form's floor, so that is the floor the controller now holds. Was:
    the warm floor reset to 0 on a revert."""
    kn = make_knowledge(state=InterfaceState(mode="serverless", replicas=1, warm_floor=3))
    kn.record_action(SwitchMode(IFACE, "serverless", "microservice", "x", cutover_replicas=3), 1.0)
    assert kn.state[IFACE].warm_floor == 0 and kn.state[IFACE].replicas == 3
    kn.state[IFACE].warm_floor = 2
    kn.record_action(SwitchMode(IFACE, "microservice", "serverless", "x", cutover_replicas=1), 2.0)
    assert kn.state[IFACE].warm_floor == 1


def test_steady_load_is_arrivals_above_one_replicas_capacity() -> None:
    kn = make_knowledge(targets=make_targets(capacity_hz=15.0))
    obs = InterfaceObservation(
        interface=IFACE, odte=MetricPoint(0.99, 1000.0), control_timeliness=MetricPoint(1.0, 1000.0),
        queue=QueueSample(0, 0, 0, 20.0),
    )
    a = assess(Snapshot(collected_at=1000.0, interfaces={IFACE: obs}), kn)[IFACE]
    assert a.arrival_rate == 20.0 and a.steady_load
    calm = InterfaceObservation(
        interface=IFACE, odte=MetricPoint(0.99, 1000.0), control_timeliness=MetricPoint(1.0, 1000.0),
        queue=QueueSample(0, 0, 0, 10.0),
    )
    assert not assess(Snapshot(collected_at=1000.0, interfaces={IFACE: calm}), kn)[IFACE].steady_load


def test_forecast_raises_the_floor_to_the_need_in_microservice_mode() -> None:
    targets = make_targets(capacity_hz=15.0, max_replicas=8)
    kn = make_knowledge(targets=targets, state=InterfaceState(mode="microservice", replicas=1),
                        config=PolicyConfig(forecast_enabled=True))
    a = make_assessment(forecast_value=50.0, forecast_horizon_seconds=60.0)
    action = only_action(plan({IFACE: a}, kn, now=1000.0))
    # ceil(50 / (15 x 0.7)) = 5 at rho* (ADR-0039 Decision 2); was 4.
    assert isinstance(action, SetReplicas) and action.target_replicas == 5


def test_the_rule_arm_never_acts_on_a_forecast() -> None:
    targets = make_targets(capacity_hz=15.0, max_replicas=8)
    kn = make_knowledge(targets=targets, config=PolicyConfig(forecast_enabled=False))
    a = make_assessment(forecast_value=50.0, forecast_horizon_seconds=60.0)
    assert isinstance(only_action(plan({IFACE: a}, kn, now=1000.0)), NoAction)


def test_a_raised_floor_is_released_one_step_once_comfortable() -> None:
    targets = make_targets(min_replicas=1, max_replicas=8)
    state = InterfaceState(mode="microservice", replicas=4, comfortable_since=0.0)
    kn = make_knowledge(targets=targets, state=state, config=PolicyConfig(forecast_enabled=False))
    early = only_action(plan({IFACE: make_assessment()}, kn, now=60.0))
    assert isinstance(early, NoAction)
    released = only_action(plan({IFACE: make_assessment()}, kn, now=200.0))
    assert isinstance(released, SetReplicas) and released.target_replicas == 3


def test_a_floor_the_arrivals_still_need_is_not_released() -> None:
    """ADR-0037, FOUND in the 03/11/2026 controller pilot: comfortable holds
    because the raised floor serves the load, so releasing it mid overload
    brought the breach straight back (three raise/release cycles per run)."""
    targets = make_targets(capacity_hz=14.7, min_replicas=1, max_replicas=8)
    state = InterfaceState(mode="microservice", replicas=2, comfortable_since=0.0)
    kn = make_knowledge(targets=targets, state=state, config=PolicyConfig(forecast_enabled=False))
    overload = make_assessment(arrival_rate=29.4)
    assert isinstance(only_action(plan({IFACE: overload}, kn, now=200.0)), NoAction)
    quiet = make_assessment(arrival_rate=5.9)
    released = only_action(plan({IFACE: quiet}, kn, now=200.0))
    assert isinstance(released, SetReplicas) and released.target_replicas == 1


def test_a_warm_floor_the_arrivals_still_need_is_not_released() -> None:
    targets = make_targets(capacity_hz=14.7)
    state = InterfaceState(mode="serverless", replicas=1, warm_floor=2, comfortable_since=0.0)
    kn = make_knowledge(targets=targets, state=state, config=PolicyConfig(forecast_enabled=False))
    assert isinstance(only_action(plan({IFACE: make_assessment(arrival_rate=20.0)}, kn, now=200.0)), NoAction)
    released = only_action(plan({IFACE: make_assessment(arrival_rate=5.9)}, kn, now=200.0))
    assert isinstance(released, SetWarmFloor) and released.min_scale == 1


def test_no_action_is_not_recorded_and_history_is_bounded() -> None:
    kn = make_knowledge(config=PolicyConfig(max_history=3))
    kn.record_action(NoAction(IFACE, "holding"), 1.0)
    assert kn.state[IFACE].history == []
    for t in range(5):
        kn.record_action(SetPlacement(IFACE, "cloud", "x"), float(t))
    assert [r.timestamp for r in kn.state[IFACE].history] == [2.0, 3.0, 4.0]
    assert all(isinstance(r, ActionRecord) for r in kn.state[IFACE].history)


def test_campaign_two_timers_are_derived_and_mutually_consistent() -> None:
    config = PolicyConfig()
    assert config.sustained_breach_seconds == 60.0
    assert config.mode_switch_min_interval_seconds >= 132.0 + 120.0  # one cutover plus drain grace
    assert config.sustained_breach_seconds < config.revert_dwell_seconds < 1800.0
    # ADR-0034: a switch is only for load lasting as long as the soonest revert.
    assert config.steady_load_seconds == config.revert_dwell_seconds


# --------------------------------------------------------------------------- #
# Campaign 4 (ADR-0038, ADR-0039): backlog, rho*, switch on exhaustion
# --------------------------------------------------------------------------- #

from eac.plan import sized_floor  # noqa: E402


def _obs(**overrides: object) -> InterfaceObservation:
    defaults: dict[str, object] = dict(
        interface=IFACE, odte=MetricPoint(0.99, 1000.0), control_timeliness=MetricPoint(1.0, 1000.0),
        queue=QueueSample(0, 0, 0, 5.0),
    )
    defaults.update(overrides)
    return InterfaceObservation(**defaults)  # type: ignore[arg-type]


def _assess_obs(obs: InterfaceObservation, kn: Knowledge | None = None, now: float = 1000.0) -> Assessment:
    kn = kn or make_knowledge()
    return assess(Snapshot(collected_at=now, interfaces={IFACE: obs}), kn)[IFACE]


def test_backlog_counts_unacknowledged_messages_with_none_ready() -> None:
    """Findings item 3: with Trigger parallelism 100 the backlog sits
    unacknowledged; messages_ready stayed 0 and no backlog rule fired."""
    kn = make_knowledge(state=InterfaceState(mode="serverless", queue_history=[(985.0, 100)]))
    a = _assess_obs(_obs(queue=QueueSample(900, 0, 900, 30.0)), kn)
    assert a.queue_ready == 0 and a.backlog == 900
    assert a.load_high and a.queue_trend == "rising"
    assert a.estimated_drain_seconds is not None and a.estimated_drain_seconds > 0
    # Comfort (the revert gate) reads the backlog too.
    assert not a.comfortable
    # An unknown count makes the backlog unknown, never half a sum.
    assert QueueSample(5, 5, None, 1.0).backlog is None
    assert QueueSample(7, 2, 5, 1.0).backlog == 7


def test_floors_are_sized_at_the_utilisation_target() -> None:
    assert PolicyConfig().target_utilisation == 0.70
    # ADR-0038 Decision 4's own example: 29.4/s at 14.7/s per replica is 3, not 2.
    assert sized_floor(29.4, 14.7, 0.70) == 3
    assert sized_floor(29.4, 14.7, 1.0) == 2
    assert sized_floor(0.0, 14.7, 0.70) == 0
    assert sized_floor(None, 14.7, 0.70) is None and sized_floor(10.0, None, 0.70) is None
    with pytest.raises(KnowledgeError):
        PolicyConfig(target_utilisation=0.0)


def test_the_release_guard_holds_a_floor_sized_at_rho_star() -> None:
    """Findings item 4: the guard released 3 -> 2 at utilisation 1 and the
    breach returned. At rho* 0.70, 29.4/s still needs 3."""
    targets = make_targets(capacity_hz=14.7, min_replicas=1, max_replicas=8)
    state = InterfaceState(mode="microservice", replicas=3, comfortable_since=0.0)
    kn = make_knowledge(targets=targets, state=state, config=PolicyConfig(forecast_enabled=False))
    assert isinstance(only_action(plan({IFACE: make_assessment(arrival_rate=29.4)}, kn, now=200.0)), NoAction)
    released = only_action(plan({IFACE: make_assessment(arrival_rate=20.0)}, kn, now=200.0))
    assert isinstance(released, SetReplicas) and released.target_replicas == 2  # 20/10.29 -> 2 <= 2


def test_scale_out_raises_a_floor_at_least_to_the_sized_need() -> None:
    targets = make_targets(capacity_hz=14.7, max_replicas=10)
    kn = make_knowledge(targets=targets, state=InterfaceState(mode="microservice", replicas=1))
    a = make_assessment(odte=0.5, odte_breaching=True, platform_breaching=True, arrival_rate=29.4)
    action = only_action(plan({IFACE: a}, kn, now=1000.0))
    assert isinstance(action, SetReplicas) and action.target_replicas == 3


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"serverless_ready_pods": MetricPoint(20.0, 1000.0)}, "at maxScale 20"),
        ({"unschedulable_pods": MetricPoint(1.0, 1000.0)}, "unschedulable"),
        ({"quota_free_cpu_cores": MetricPoint(0.1, 1000.0)}, "quota CPU headroom"),
        ({"quota_free_pods": MetricPoint(0.0, 1000.0)}, "quota pod headroom"),
    ],
)
def test_each_observed_exhaustion_arm_marks_serverless_exhausted(overrides: dict, fragment: str) -> None:
    a = _assess_obs(_obs(**overrides))
    assert a.serverless_exhausted and fragment in (a.exhaustion_reason or "")


def test_quota_headroom_is_one_full_serverless_pod_request() -> None:
    """ADR-0040 Decision 4: the quota charges a serverless twin pod its twin
    container (250m) plus Knative's queue-proxy (25m, its default request,
    verified live 07/11/2026). With 0.26 cores free a 250m container would
    fit but the pod would not, so that is exhaustion; 0.275 free is not."""
    assert PolicyConfig().quota_pod_cpu_cores == pytest.approx(0.275)
    short = _assess_obs(_obs(quota_free_cpu_cores=MetricPoint(0.26, 1000.0)))
    assert short.serverless_exhausted and "< one pod's 0.275 cores" in (short.exhaustion_reason or "")
    assert not _assess_obs(_obs(quota_free_cpu_cores=MetricPoint(0.275, 1000.0))).serverless_exhausted


def test_unavailable_or_healthy_exhaustion_inputs_are_not_exhaustion() -> None:
    assert not _assess_obs(_obs()).serverless_exhausted  # every input unavailable
    healthy = _obs(
        serverless_ready_pods=MetricPoint(19.0, 1000.0), unschedulable_pods=MetricPoint(0.0, 1000.0),
        quota_free_cpu_cores=MetricPoint(0.5, 1000.0), quota_free_pods=MetricPoint(3.0, 1000.0),
    )
    assert not _assess_obs(healthy).serverless_exhausted
    nan = MetricPoint(None, None)
    assert not _assess_obs(_obs(serverless_ready_pods=nan, quota_free_cpu_cores=nan)).serverless_exhausted


def _drive(kn: Knowledge, a: Assessment, now: float) -> list:
    kn.update_condition_timers(
        IFACE, breaching=a.platform_breaching, high_load=a.load_high, comfortable=a.comfortable,
        steady_load=a.steady_load, exhausted_behind=a.serverless_exhausted and a.behind, now=now,
    )
    return plan({IFACE: a}, kn, now=now)


def test_switch_only_after_two_periods_of_exhausted_and_behind() -> None:
    targets = make_targets(capacity_hz=14.7, max_replicas=10)
    kn = make_knowledge(targets=targets, config=PolicyConfig(forecast_enabled=False))
    a = make_assessment(
        odte=0.5, odte_breaching=True, odte_comfortable=False, comfortable=False, platform_breaching=True,
        timeliness_breaching=True, control_timeliness=0.5, arrival_rate=29.4,
        serverless_exhausted=True, exhaustion_reason="ready pods 20 at maxScale 20",
        behind=True, behind_reason="control timeliness 0.500 < target",
    )
    for t in (0.0, 60.0, 119.0):
        assert not any(isinstance(x, SwitchMode) for x in _drive(kn, a, t)), t
    switch = only_action([x for x in _drive(kn, a, 120.0) if isinstance(x, SwitchMode)])
    assert switch.to_mode == "microservice"
    assert "serverless exhausted (ready pods 20 at maxScale 20)" in switch.reason
    # ADR-0039 Decision 4: sized before cutover, ceil(29.4 / (14.7 x 0.7)) = 3.
    assert switch.cutover_replicas == 3
    # The switch sizes its own target form: no warm floor alongside it.
    assert not any(isinstance(x, SetWarmFloor) for x in _drive(kn, a, 120.0))


def test_an_interrupted_condition_restarts_the_switch_window() -> None:
    kn = make_knowledge(config=PolicyConfig(forecast_enabled=False))
    both = make_assessment(serverless_exhausted=True, exhaustion_reason="x", behind=True, behind_reason="y")
    only_exhausted = make_assessment(serverless_exhausted=True, exhaustion_reason="x", behind=False)
    only_behind = make_assessment(serverless_exhausted=False, behind=True, behind_reason="y")
    _drive(kn, both, 0.0)
    _drive(kn, only_exhausted, 60.0)
    assert not any(isinstance(x, SwitchMode) for x in _drive(kn, both, 120.0))
    assert not any(isinstance(x, SwitchMode) for x in _drive(kn, both, 239.0))
    assert any(isinstance(x, SwitchMode) for x in _drive(kn, both, 240.0))
    # Neither condition alone ever switches, however long it lasts.
    for single in (only_exhausted, only_behind):
        kn2 = make_knowledge(config=PolicyConfig(forecast_enabled=False))
        for t in range(0, 3600, 15):
            assert not any(isinstance(x, SwitchMode) for x in _drive(kn2, single, float(t)))


def test_unavailable_exhaustion_data_never_switches() -> None:
    """The twin is behind for an hour, but no exhaustion input was read:
    unavailable means not exhausted, never a switch."""
    kn = make_knowledge(targets=make_targets(capacity_hz=14.7), config=PolicyConfig(forecast_enabled=False))
    for t in range(0, 3600, 15):
        obs = _obs(odte=MetricPoint(0.5, float(t)), control_timeliness=MetricPoint(0.3, float(t)),
                   queue=QueueSample(10 * t, 0, 10 * t, 29.4))
        a = assess(Snapshot(collected_at=float(t), interfaces={IFACE: obs}), kn)[IFACE]
        assert a.behind and not a.serverless_exhausted
        actions = _drive(kn, a, float(t))
        kn.record_observation(IFACE, collected_at=float(t), backlog=a.backlog, forecast=None)
        for action in actions:
            if not isinstance(action, NoAction):
                kn.record_action(action, float(t))
        assert not any(isinstance(x, SwitchMode) for x in actions), t


def test_a_revert_sizes_the_serverless_form_too() -> None:
    targets = make_targets(capacity_hz=14.7)
    kn = make_knowledge(targets=targets, state=InterfaceState(mode="microservice", replicas=3))
    now = 100_000.0
    kn.state[IFACE].comfortable_since = now - kn.config.revert_dwell_seconds - 1.0
    switch = only_action([a for a in plan({IFACE: make_assessment(arrival_rate=12.0)}, kn, now=now)
                          if isinstance(a, SwitchMode)])
    assert switch.to_mode == "serverless" and switch.cutover_replicas == 2  # ceil(12 / 10.29)
    unknown = only_action([a for a in plan({IFACE: make_assessment()}, kn, now=now) if isinstance(a, SwitchMode)])
    assert unknown.cutover_replicas == 1  # no arrival rate: ADR-0026's floor of 1
