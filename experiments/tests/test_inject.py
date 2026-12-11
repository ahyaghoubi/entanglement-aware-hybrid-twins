"""Tests for the degradation injectors, harness/inject.py (ADR-0018).

The property worth pinning here is not that an injection fires. It is that a
degradation scenario whose degradation **did not** happen is loudly invalid.
Until 13/09/2026 the injectors were definition-only, so
``smart-city-5n-device-dropout`` would have run as an ordinary steady-load
run, passed every fidelity monitor, and produced a run record
indistinguishable from a valid one -- with four pre-registered criteria
decided on it. Several tests below exist specifically to make that state
unreachable again.

Nothing here waits: ``clock`` and ``sleep`` are injected, so a 900 s run's
schedule is exercised in microseconds.
"""

from __future__ import annotations

import pytest

from harness import inject
from harness.fidelity import check_degradation_injected
from harness.matrix import InjectorDef, ScenarioDef
from harness.runner import DryRunRunner, ScriptedResponse


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


INJECTORS = {
    "device-dropout": InjectorDef(
        id="device-dropout", type="device_dropout", label="Device drop-out",
        default_target_fraction=0.2, recovery="abrupt",
    ),
    "network-latency-loss": InjectorDef(
        id="network-latency-loss", type="netem", label="netem",
        netem_profile_ref="experiments/configs/netem/profiles/edge-link.json",
    ),
}


def _scenario(injector: dict | None, *, kind: str = "degradation", duration: float = 900.0) -> ScenarioDef:
    return ScenarioDef(
        id="smart-city-5n-device-dropout",
        kind=kind,
        label="dropout",
        workload="smart-city-5n",
        contingent=False,
        duration_seconds=duration,
        arrival_rate_profile={"type": "ramp", "start_rate_hz": 5.0, "end_rate_hz": 40.0},
        degradation_injector=injector,
        seed_policy={},
        serves={},
        generator={"queue": {"tool": "emqtt-bench", "config": "c.json"}},
    )


class _FakeClock:
    """A clock that only moves when something sleeps, so a 300 s wait costs
    nothing and the instant the injector records is exactly predictable."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


# --------------------------------------------------------------------------- #
# Plans
# --------------------------------------------------------------------------- #


def test_a_scenario_with_no_injector_plans_nothing() -> None:
    assert inject.build_injection_plan(_scenario(None, kind="load_shape"), INJECTORS) is None


def test_an_unresolvable_injector_ref_raises_rather_than_running_undegraded() -> None:
    """The asymmetry is the point. No injector means nothing happens; a NAMED
    injector that cannot be resolved means this run would proceed as an
    undegraded one under a degradation scenario's name."""
    scenario = _scenario({"ref": "device-dropout", "onset_seconds": 300, "duration_seconds": 300})
    with pytest.raises(inject.InjectionError, match="not defined in the injector registry"):
        inject.build_injection_plan(scenario, {})


def test_an_injection_that_would_outlive_the_run_is_refused() -> None:
    """Recovery after the load stopped would record an onset with no
    recovery, which is the shape of a failed injection rather than a valid
    one."""
    scenario = _scenario({"ref": "device-dropout", "onset_seconds": 800, "duration_seconds": 300})
    with pytest.raises(inject.InjectionError, match="does not fit inside"):
        inject.build_injection_plan(scenario, INJECTORS)


@pytest.mark.parametrize("fraction", [0.0, 1.0, 1.5])
def test_a_dropout_fraction_outside_the_open_unit_interval_is_refused(fraction: float) -> None:
    """0 degrades nothing and 1 stops the whole workload, which is an outage
    rather than the partial drop-out this injector models."""
    scenario = _scenario(
        {"ref": "device-dropout", "onset_seconds": 300, "duration_seconds": 300,
         "target_fraction_override": fraction}
    )
    with pytest.raises(inject.InjectionError, match="strictly between 0 and 1"):
        inject.build_injection_plan(scenario, INJECTORS)


def test_the_scenario_overrides_the_injector_default_fraction() -> None:
    scenario = _scenario(
        {"ref": "device-dropout", "onset_seconds": 300, "duration_seconds": 300,
         "target_fraction_override": 0.5}
    )
    plan = inject.build_injection_plan(scenario, INJECTORS)
    assert plan is not None and plan.target_fraction == pytest.approx(0.5)


def test_netem_plans_a_command_pair_that_skips_calibration() -> None:
    """calibrate.sh's own calibration step pings 20 times after applying the
    qdisc: right before a campaign, wrong inside one -- it would put unrelated
    traffic on the link being shaped and delay the recovery by as much."""
    scenario = _scenario({"ref": "network-latency-loss", "onset_seconds": 300, "duration_seconds": 300})
    plan = inject.build_injection_plan(scenario, INJECTORS)
    assert plan is not None
    assert plan.mechanism == "command"
    assert "--no-measure" in plan.onset_commands[0]
    assert "--teardown" in plan.recovery_commands[0]
    assert "--yes" in plan.onset_commands[0], "the script does nothing without it"


# --------------------------------------------------------------------------- #
# Execution
# --------------------------------------------------------------------------- #


def _netem_plan() -> inject.InjectionPlan:
    plan = inject.build_injection_plan(
        _scenario({"ref": "network-latency-loss", "onset_seconds": 300, "duration_seconds": 300}), INJECTORS
    )
    assert plan is not None
    return plan


def test_a_command_injection_fires_at_the_onset_and_recovers_after_the_duration() -> None:
    clock = _FakeClock(start=1000.0)
    runner = DryRunRunner()
    outcome = inject.execute_injection(
        _netem_plan(), runner=runner, clock=clock, sleep=clock.sleep, load_start_epoch=1000.0
    )
    assert outcome.applied
    assert outcome.onset_epoch_seconds == pytest.approx(1300.0)
    assert outcome.recovery_epoch_seconds == pytest.approx(1600.0)
    assert outcome.source == "harness-timer"
    assert [c["phase"] for c in outcome.command_results] == ["onset", "recovery"]
    assert runner.calls_matching("--no-measure") and runner.calls_matching("--teardown")


def test_the_wait_is_stepped_so_the_instant_does_not_absorb_one_long_sleeps_error() -> None:
    clock = _FakeClock(start=1000.0)
    inject.execute_injection(
        _netem_plan(), runner=DryRunRunner(), clock=clock, sleep=clock.sleep, load_start_epoch=1000.0
    )
    assert len(clock.slept) == 600, "300s of onset wait plus 300s of window, in 1s steps"
    assert max(clock.slept) <= 1.0


def test_a_failed_onset_is_not_recorded_as_an_injection() -> None:
    clock = _FakeClock()
    runner = DryRunRunner(scripts={"--no-measure": ScriptedResponse(returncode=1, stderr="tc: no such device")})
    outcome = inject.execute_injection(
        _netem_plan(), runner=runner, clock=clock, sleep=clock.sleep, load_start_epoch=1000.0
    )
    assert not outcome.applied
    assert "did not degrade anything" in outcome.detail
    assert not runner.calls_matching("--teardown"), "nothing to tear down, and trying would mislead"


def test_a_failed_recovery_keeps_the_real_onset_but_flags_the_machine() -> None:
    """The onset DID happen, so the instant is real and the metric derived
    from it stands; what failed is putting the testbed back, which is a
    problem for the NEXT run."""
    clock = _FakeClock()
    runner = DryRunRunner(scripts={"--teardown": ScriptedResponse(returncode=2, stderr="RTNETLINK")})
    outcome = inject.execute_injection(
        _netem_plan(), runner=runner, clock=clock, sleep=clock.sleep, load_start_epoch=1000.0
    )
    assert outcome.onset_epoch_seconds is not None
    assert outcome.recovery_epoch_seconds is None
    assert "may still be in place" in outcome.detail


def test_a_generator_injection_fires_nothing_itself() -> None:
    plan = inject.build_injection_plan(
        _scenario({"ref": "device-dropout", "onset_seconds": 300, "duration_seconds": 300}), INJECTORS
    )
    assert plan is not None
    clock = _FakeClock()
    runner = DryRunRunner()
    outcome = inject.execute_injection(
        plan, runner=runner, clock=clock, sleep=clock.sleep, load_start_epoch=1000.0
    )
    assert outcome.source == "pending"
    assert runner.calls == [], "the drop-out is inside the publisher, not fired at it"
    assert clock.slept == []


# --------------------------------------------------------------------------- #
# Generator-reported instants
# --------------------------------------------------------------------------- #


def _dropout_plan() -> inject.InjectionPlan:
    plan = inject.build_injection_plan(
        _scenario({"ref": "device-dropout", "onset_seconds": 300, "duration_seconds": 300}), INJECTORS
    )
    assert plan is not None
    return plan


def test_the_instants_come_from_the_shard_that_actually_stopped_publishing() -> None:
    """A harness-side timer knows when it FIRED, not when publishing ceased,
    and the difference is exactly what reaction_time is measured against."""
    stdout = (
        "segment 10: 9.0 Hz for 30.000s\n"
        "INJECTION device-dropout onset 1789296857.826275\n"
        "INJECTION device-dropout recovery 1789296861.865613\n"
        "pub_succ(total): 12\n"
    )
    outcome = inject.resolve_injection(_dropout_plan(), None, [stdout])
    assert outcome is not None and outcome.applied
    assert outcome.source == "generator"
    assert outcome.onset_epoch_seconds == pytest.approx(1789296857.826275)
    assert outcome.recovery_epoch_seconds == pytest.approx(1789296861.865613)


def test_a_publisher_that_never_reported_stopping_is_not_an_injection() -> None:
    """The likeliest real cause is a missing emqtt_bench binary, which exits
    127 before publishing anything -- so the reason names it."""
    outcome = inject.resolve_injection(_dropout_plan(), None, ["pub_succ(total): 0\n", ""])
    assert outcome is not None and not outcome.applied
    assert "emqtt_bench binary" in outcome.detail


def test_an_onset_with_no_recovery_marker_says_the_load_is_not_what_the_scenario_asked_for() -> None:
    outcome = inject.resolve_injection(
        _dropout_plan(), None, ["INJECTION device-dropout onset 1789296857.8\n"]
    )
    assert outcome is not None
    assert outcome.applied
    assert outcome.recovery_epoch_seconds is None
    assert "never reported resuming" in outcome.detail


def test_markers_are_found_among_ordinary_generator_chatter() -> None:
    parsed = inject.parse_injection_markers(
        "noise\nINJECTION x onset 100.5\nmore noise INJECTION not-a-marker\nINJECTION x recovery 400\n"
    )
    assert parsed == {"onset": 100.5, "recovery": 400.0}


def test_shard_flags_split_the_rate_and_the_device_space() -> None:
    """Two shards must be DIFFERENT devices rather than the same devices
    publishing twice, or the retained shard would keep the dropped ones'
    topics alive and the drop-out would be invisible in ODTE."""
    plan = _dropout_plan()
    retained = inject.shard_flags(plan, droppable=False)
    droppable = inject.shard_flags(plan, droppable=True)
    assert retained[retained.index("--rate-scale") + 1] == "0.8"
    assert droppable[droppable.index("--rate-scale") + 1] == "0.2"
    assert retained[retained.index("--instance-offset") + 1] != droppable[droppable.index("--instance-offset") + 1]
    assert "--blackout-start" in droppable and "--blackout-start" not in retained


# --------------------------------------------------------------------------- #
# The monitor that makes a missed injection loud
# --------------------------------------------------------------------------- #


def test_a_degradation_run_with_no_injection_is_invalid() -> None:
    check = check_degradation_injected(scenario_kind="degradation", injection=None)
    assert not check.passed
    assert "under a degradation scenario's name" in check.detail


def test_a_degradation_run_whose_injection_failed_is_invalid() -> None:
    failed = inject.resolve_injection(_dropout_plan(), None, [""])
    check = check_degradation_injected(scenario_kind="degradation", injection=failed)
    assert not check.passed


def test_a_degradation_run_that_never_recovered_is_invalid() -> None:
    outcome = inject.resolve_injection(_dropout_plan(), None, ["INJECTION device-dropout onset 100\n"])
    check = check_degradation_injected(scenario_kind="degradation", injection=outcome)
    assert not check.passed
    assert "never recovered" in check.detail


def test_a_load_shape_run_is_not_asked_for_a_degradation() -> None:
    assert check_degradation_injected(scenario_kind="load_shape", injection=None).passed


def test_a_successful_injection_passes_and_records_its_instants() -> None:
    outcome = inject.resolve_injection(
        _dropout_plan(), None, ["INJECTION device-dropout onset 100\nINJECTION device-dropout recovery 400\n"]
    )
    check = check_degradation_injected(scenario_kind="degradation", injection=outcome)
    assert check.passed
    assert "300.0s" in check.detail
    assert "generator" in check.detail


# --------------------------------------------------------------------------- #
# The stimulus a reaction is measured against
# --------------------------------------------------------------------------- #


def _burst_scenario(**overrides) -> ScenarioDef:
    base = dict(
        id="smart-city-5n-burst", kind="load_shape", label="burst", workload="smart-city-5n",
        contingent=False, duration_seconds=900.0,
        arrival_rate_profile={
            "type": "burst", "baseline_rate_hz": 20.0, "burst_rate_hz": 160.0,
            "burst_duration_seconds": 30, "burst_count": 4, "shape": "step",
        },
        degradation_injector=None, seed_policy={}, serves={},
        generator={"http": {"tool": "k6", "config": "burst.js"}},
    )
    base.update(overrides)
    return ScenarioDef(**base)


def test_a_burst_scenarios_stimulus_is_its_own_first_step_up() -> None:
    """The pre-registered reaction-time criterion names a burst scenario AND a
    degradation one. Measuring only against injections would have left every
    burst run with no metric, quietly halving that criterion's evidence."""
    stimulus = inject.resolve_stimulus(_burst_scenario(), injection=None, load_start_epoch=1000.0)
    assert stimulus.epoch_seconds == pytest.approx(1156.0)
    assert stimulus.source == "derived"
    assert "not observed" in stimulus.detail


def test_the_derived_burst_onset_matches_the_k6_script_that_produces_the_step() -> None:
    """`first_burst_onset_seconds` duplicates burst.js's own stage
    arithmetic. The duplication is deliberate -- the alternative is parsing
    JavaScript -- so it is pinned here against the real scenario's numbers,
    computed the way burst.js computes them (integer division, then the
    baseline segment BEFORE the first step)."""
    import json as _json
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parents[2]
    scenario = next(
        s for s in _json.loads((root / "experiments" / "matrix" / "scenarios.json").read_text())["scenarios"]
        if s["id"] == "smart-city-5n-burst"
    )
    profile = scenario["arrival_rate_profile"]
    duration = scenario["duration_seconds"]

    burst_total = profile["burst_count"] * profile["burst_duration_seconds"]
    expected = (duration - burst_total) // (profile["burst_count"] + 1)
    assert inject.first_burst_onset_seconds(profile, duration) == pytest.approx(expected)

    source = (root / "experiments" / "configs" / "k6" / "burst.js").read_text()
    assert re.search(r"baselineSegment\s*=\s*Math\.floor\(baselineTotal\s*/\s*\(BURST_COUNT \+ 1\)\)", source), (
        "burst.js's stage arithmetic changed; first_burst_onset_seconds must change with it or the "
        "derived stimulus instant stops matching the load it claims to describe"
    )


def test_a_ramp_scenario_has_no_stimulus_at_all() -> None:
    """Nothing steps and nothing is injected, so there is nothing to react
    TO -- which is a different statement from "the platform did not react"."""
    stimulus = inject.resolve_stimulus(
        _burst_scenario(arrival_rate_profile={"type": "ramp", "start_rate_hz": 5.0, "end_rate_hz": 40.0}),
        injection=None, load_start_epoch=1000.0,
    )
    assert stimulus.epoch_seconds is None
    assert "neither injects a degradation nor steps" in stimulus.detail


def test_an_injection_beats_a_derived_instant() -> None:
    """A degradation scenario that also bursts is measured against the thing
    that was actually injected and actually timestamped."""
    injected = inject.resolve_injection(
        _dropout_plan(), None, ["INJECTION device-dropout onset 5000\nINJECTION device-dropout recovery 5300\n"]
    )
    stimulus = inject.resolve_stimulus(
        _burst_scenario(kind="degradation"), injection=injected, load_start_epoch=1000.0
    )
    assert stimulus.epoch_seconds == pytest.approx(5000.0)
    assert stimulus.source == "injection"


def test_a_failed_injection_does_not_fall_back_to_a_derived_instant() -> None:
    """Silently measuring a failed degradation run against its burst profile
    would report a reaction time for a degradation that never happened."""
    failed = inject.resolve_injection(_dropout_plan(), None, [""])
    stimulus = inject.resolve_stimulus(
        _burst_scenario(kind="degradation"), injection=failed, load_start_epoch=1000.0
    )
    assert stimulus.epoch_seconds is None
    assert "did not take effect" in stimulus.detail


def test_bursts_that_do_not_fit_the_run_have_no_derivable_onset() -> None:
    assert inject.first_burst_onset_seconds(
        {"type": "burst", "burst_count": 10, "burst_duration_seconds": 100}, 900.0
    ) is None
