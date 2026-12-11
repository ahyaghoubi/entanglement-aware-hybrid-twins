"""Execute a scenario's degradation injector, and record when it actually
happened.

Until 13/09/2026 this module did not exist and
``experiments/scenarios/degradation-injectors.json`` was **definition only**:
:mod:`harness.matrix` loaded the injectors, cross-referenced them against the
scenarios that name them, and nothing ever ran one. The consequence was worse
than a missing metric. ``smart-city-5n-device-dropout`` -- the only
non-contingent degradation scenario, and one that four pre-registered
criteria name -- would have executed as an ordinary steady-load run, passed
every fidelity monitor, and produced a run record indistinguishable from a
valid one while measuring nothing at all.

ADR-0018 sets the two rules this module implements.

**Each injector acts at the layer it models.** There is deliberately no
single injection mechanism, because a degradation is only meaningful where
the thing being degraded lives:

``device_dropout``
    Injected *in the publisher*. The queue generator is split into two
    concurrent shards (:func:`harness.run.build_load_plan`) -- a retained
    shard at ``1 - f`` of the rate and a droppable shard at ``f``, publishing
    as disjoint device instances. The droppable shard stops publishing for
    the injection window and resumes abruptly. Nothing here fires; the shard
    reports the instants it actually stopped and resumed.

``netem``
    Injected *on the link*, by ``experiments/configs/netem/calibrate.sh``,
    fired from a timer thread while the load runs.

**Each instant comes from whoever actually knows it.** A harness-side timer
does not know when publishing ceased -- the publisher does, and it says so on
stdout. Conversely nothing but ``tc``'s own return bounds when shaping began.
:class:`InjectionOutcome` records which source each instant came from, the
same way every :class:`harness.live.Measurement` does.

Everything external goes through :class:`harness.runner.CommandRunner`, and
the waiting goes through injected ``clock``/``sleep`` callables, so the whole
schedule is drivable from a test in no time at all.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .matrix import InjectorDef, ScenarioDef
from .runner import CommandRunner

__all__ = [
    "INJECTION_MARKER_PREFIX",
    "InjectionError",
    "InjectionOutcome",
    "InjectionPlan",
    "NETEM_CALIBRATE_SCRIPT",
    "Stimulus",
    "build_injection_plan",
    "execute_injection",
    "first_burst_onset_seconds",
    "parse_injection_markers",
    "resolve_injection",
    "resolve_stimulus",
]

# The line the droppable publisher shard prints when it actually enters and
# leaves its blackout, e.g. ``INJECTION device-dropout onset 1789296321.984``.
# Read from the shard's stdout, exactly as `pub_succ(total)` already is.
INJECTION_MARKER_PREFIX = "INJECTION"
_MARKER_RE = re.compile(
    rf"^{INJECTION_MARKER_PREFIX}\s+(?P<injector>\S+)\s+(?P<phase>onset|recovery)\s+(?P<epoch>\d+(?:\.\d+)?)\s*$",
    re.MULTILINE,
)

NETEM_CALIBRATE_SCRIPT = "experiments/configs/netem/calibrate.sh"

# Mechanisms. "generator" means the load generator carries the injection
# itself and timestamps it; "command" means this module fires a command pair
# on a timer.
_GENERATOR = "generator"
_COMMAND = "command"

# work_scaling (campaign 2, ADR-0029): the publisher multiplies the per-event
# work_ms it sends for the window, so the twins' capacity drops and the
# platform can respond -- unlike a dropout, which only lowers R at the source.
_MECHANISM_BY_TYPE = {"device_dropout": _GENERATOR, "netem": _COMMAND, "work_scaling": _GENERATOR}


class InjectionError(Exception):
    """Raised when a scenario's injector cannot be turned into a plan.

    Loud rather than silent, deliberately: a degradation scenario that
    quietly ran without its degradation is the exact failure this module
    exists to prevent.
    """


# --------------------------------------------------------------------------- #
# Plan
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class InjectionPlan:
    """What this run will degrade, when, for how long, and by what means."""

    injector_id: str
    type: str
    mechanism: str
    onset_seconds: float
    duration_seconds: float
    target_fraction: float | None = None
    netem_profile: str | None = None
    factor: float | None = None
    onset_commands: tuple[tuple[str, ...], ...] = ()
    recovery_commands: tuple[tuple[str, ...], ...] = ()
    detail: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "injector_id": self.injector_id,
            "type": self.type,
            "mechanism": self.mechanism,
            "onset_seconds": self.onset_seconds,
            "duration_seconds": self.duration_seconds,
            "target_fraction": self.target_fraction,
            "netem_profile": self.netem_profile,
            "factor": self.factor,
            "onset_commands": [list(c) for c in self.onset_commands],
            "recovery_commands": [list(c) for c in self.recovery_commands],
            "detail": self.detail,
        }


def build_injection_plan(
    scenario: ScenarioDef, injectors: Mapping[str, InjectorDef]
) -> InjectionPlan | None:
    """Resolve ``scenario.degradation_injector`` into an executable plan, or
    ``None`` when the scenario declares no injector.

    Note the asymmetry, which is intentional. A scenario with no injector
    returns ``None`` and nothing happens. A scenario that *names* an injector
    which cannot be resolved raises -- because that run would otherwise
    proceed as an undegraded one under a degradation scenario's name, which
    is not a degraded state of the experiment but a silently wrong one.
    """
    declared = scenario.degradation_injector
    if not declared:
        return None

    ref = declared.get("ref")
    if not ref:
        raise InjectionError(f"scenario {scenario.id!r}: degradation_injector has no 'ref'")
    definition = injectors.get(ref)
    if definition is None:
        raise InjectionError(
            f"scenario {scenario.id!r} names degradation injector {ref!r}, which is not defined in "
            f"the injector registry (experiments/scenarios/degradation-injectors.json). The run "
            f"matrix was loaded without one -- pass --injectors, or the scenario would run "
            f"undegraded under a degradation scenario's name"
        )

    mechanism = _MECHANISM_BY_TYPE.get(definition.type)
    if mechanism is None:
        raise InjectionError(
            f"injector {ref!r} has type {definition.type!r}, which nothing in harness.inject knows "
            f"how to execute (known: {sorted(_MECHANISM_BY_TYPE)})"
        )

    onset = float(declared.get("onset_seconds", 0.0))
    duration = float(declared.get("duration_seconds", 0.0))
    if onset < 0 or duration <= 0:
        raise InjectionError(
            f"scenario {scenario.id!r}: injection needs onset_seconds >= 0 and duration_seconds > 0, "
            f"got onset={onset} duration={duration}"
        )
    if onset + duration > float(scenario.duration_seconds):
        raise InjectionError(
            f"scenario {scenario.id!r}: injection window {onset}..{onset + duration}s does not fit "
            f"inside the scenario's own {scenario.duration_seconds}s -- the recovery would land "
            f"after the load stopped, and the run would record an onset with no recovery"
        )

    if definition.type == "device_dropout":
        override = declared.get("target_fraction_override")
        fraction = float(override) if override is not None else definition.default_target_fraction
        if fraction is None:
            raise InjectionError(
                f"injector {ref!r} declares no default_target_fraction and the scenario overrides "
                f"none, so 'a fraction of publishers' has no value"
            )
        if not 0.0 < fraction < 1.0:
            raise InjectionError(
                f"injector {ref!r}: target fraction must be strictly between 0 and 1 (got "
                f"{fraction}); 0 degrades nothing and 1 stops the whole workload, which is an "
                f"outage rather than the partial drop-out this injector models"
            )
        return InjectionPlan(
            injector_id=ref,
            type=definition.type,
            mechanism=mechanism,
            onset_seconds=onset,
            duration_seconds=duration,
            target_fraction=fraction,
            detail=(
                f"{fraction:.0%} of the queue generator's device publishers stop publishing from "
                f"t+{onset:.0f}s for {duration:.0f}s, then resume abruptly; the shard timestamps "
                f"its own blackout and the harness reads those instants from its stdout"
            ),
        )

    if definition.type == "work_scaling":
        override = declared.get("factor_override")
        factor = float(override) if override is not None else definition.default_factor
        if factor is None or factor <= 1.0:
            raise InjectionError(
                f"injector {ref!r}: a work-scaling factor must be greater than 1 (got {factor}); "
                f"at or below 1 nothing is degraded"
            )
        return InjectionPlan(
            injector_id=ref,
            type=definition.type,
            mechanism=mechanism,
            onset_seconds=onset,
            duration_seconds=duration,
            factor=factor,
            detail=(
                f"the publisher multiplies the per-event work_ms by {factor:g} from t+{onset:.0f}s for "
                f"{duration:.0f}s, so each twin replica's capacity drops; it timestamps the window itself"
            ),
        )

    # netem: one command pair, fired on a timer alongside the load.
    profile = definition.netem_profile_ref
    if not profile:
        raise InjectionError(f"injector {ref!r} is of type 'netem' but names no netem_profile_ref")
    return InjectionPlan(
        injector_id=ref,
        type=definition.type,
        mechanism=mechanism,
        onset_seconds=onset,
        duration_seconds=duration,
        netem_profile=profile,
        # --no-measure, not the script's default: calibrate.sh's calibration
        # step pings 20 times after applying the qdisc, which is right before
        # a campaign and wrong inside one -- it would put ~20s of unrelated
        # traffic on the link being shaped and delay the recovery by the same
        # amount. Calibration is a pre-campaign step (ADR-0010), not an
        # injection step.
        onset_commands=(("bash", NETEM_CALIBRATE_SCRIPT, profile, "--yes", "--no-measure"),),
        recovery_commands=(("bash", NETEM_CALIBRATE_SCRIPT, profile, "--yes", "--teardown"),),
        detail=(
            f"tc netem shapes the inter-tier link per {profile} from t+{onset:.0f}s for "
            f"{duration:.0f}s; the qdisc is removed at recovery"
        ),
    )


# --------------------------------------------------------------------------- #
# Outcome
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class InjectionOutcome:
    """When the injection actually happened, and how that is known.

    ``applied`` is the single question the fidelity monitor asks: did this
    degradation scenario's degradation occur? An outcome with no onset
    instant is not applied, whatever else went right.
    """

    plan: InjectionPlan
    onset_epoch_seconds: float | None = None
    recovery_epoch_seconds: float | None = None
    source: str = "unavailable"
    detail: str = ""
    command_results: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    @property
    def applied(self) -> bool:
        return self.onset_epoch_seconds is not None

    def to_json(self) -> dict[str, Any]:
        return {
            "plan": self.plan.to_json(),
            "applied": self.applied,
            "onset_epoch_seconds": self.onset_epoch_seconds,
            "recovery_epoch_seconds": self.recovery_epoch_seconds,
            "observed_duration_seconds": (
                None
                if self.onset_epoch_seconds is None or self.recovery_epoch_seconds is None
                else round(self.recovery_epoch_seconds - self.onset_epoch_seconds, 3)
            ),
            "source": self.source,
            "detail": self.detail,
            "commands": list(self.command_results),
        }


def _failed(plan: InjectionPlan, reason: str, results: Sequence[dict[str, Any]] = ()) -> InjectionOutcome:
    return InjectionOutcome(plan=plan, source="unavailable", detail=reason, command_results=tuple(results))


# --------------------------------------------------------------------------- #
# Execution
# --------------------------------------------------------------------------- #


def execute_injection(
    plan: InjectionPlan,
    *,
    runner: CommandRunner,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    load_start_epoch: float,
    dry_run: bool = False,
) -> InjectionOutcome:
    """Wait until the injection is due, fire it, wait out its window, undo it.

    Blocking by design -- ``run.py`` runs this on its own thread alongside the
    load, which is the only arrangement in which "300 s into the run" means
    anything. ``clock`` and ``sleep`` are injected so a test drives the whole
    schedule with no elapsed time.

    For a ``generator``-mechanism plan this fires nothing and returns a
    pending outcome immediately: the injection is inside the load generator,
    and :func:`resolve_injection` recovers its instants from the generator's
    own output afterwards.

    In ``dry_run`` the commands are still handed to the runner -- recording
    what the harness *would* invoke is the whole point of a dry run -- but
    nothing is waited for and the instants are computed from the plan rather
    than observed. The run record is marked ``fidelity.synthetic`` either way.
    """
    if plan.mechanism == _GENERATOR:
        return InjectionOutcome(
            plan=plan,
            source="pending",
            detail=(
                "the injection is carried by the load generator itself; instants are read from its "
                "output once the load has finished"
            ),
        )

    results: list[dict[str, Any]] = []

    def fire(commands: Sequence[Sequence[str]], phase: str) -> bool:
        ok = True
        for command in commands:
            completed = runner.run(list(command), timeout=120.0)
            results.append(
                {
                    "phase": phase,
                    "argv": list(command),
                    "returncode": completed.returncode,
                    "stderr": completed.stderr[-400:],
                }
            )
            if completed.returncode != 0:
                ok = False
        return ok

    if not dry_run:
        _sleep_until(load_start_epoch + plan.onset_seconds, clock=clock, sleep=sleep)
    onset_epoch = clock() if not dry_run else load_start_epoch + plan.onset_seconds
    if not fire(plan.onset_commands, "onset"):
        # No recovery is attempted for an onset that failed: there may be a
        # partially-applied qdisc, and tearing down what was never applied
        # would report a second, misleading failure. The run is invalid, and
        # the operator sees exactly the command that failed.
        return _failed(
            plan,
            f"onset command failed; the {plan.type} degradation was not applied, so this "
            f"degradation run did not degrade anything",
            results,
        )

    if not dry_run:
        _sleep_until(onset_epoch + plan.duration_seconds, clock=clock, sleep=sleep)
    recovery_epoch = clock() if not dry_run else onset_epoch + plan.duration_seconds
    recovered = fire(plan.recovery_commands, "recovery")

    source = "harness-timer" if not dry_run else "synthetic (dry-run: nothing was waited for or applied)"
    if not recovered:
        # The onset DID happen, so the injection instant is real and the
        # metric derived from it stands; what failed is putting the testbed
        # back. That is a machine-state problem for the NEXT run, and it is
        # said in those terms rather than silently voiding this one.
        return InjectionOutcome(
            plan=plan,
            onset_epoch_seconds=onset_epoch,
            recovery_epoch_seconds=None,
            source=source,
            detail=(
                f"{plan.type} applied at {onset_epoch:.3f} but the recovery command FAILED: the "
                f"impairment may still be in place, and every subsequent run on this machine is "
                f"suspect until it is removed by hand"
            ),
            command_results=tuple(results),
        )

    return InjectionOutcome(
        plan=plan,
        onset_epoch_seconds=onset_epoch,
        recovery_epoch_seconds=recovery_epoch,
        source=source,
        detail=f"{plan.detail}; fired by the harness and timed from the command's own return",
        command_results=tuple(results),
    )


def _sleep_until(target_epoch: float, *, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
    """Sleep in bounded steps until ``target_epoch``.

    Stepped rather than one long sleep so the wait re-reads the clock as it
    goes: a single ``sleep(300)`` accumulates the whole of its own scheduling
    error into the injection instant, and the instant is the one number this
    module exists to get right.
    """
    while True:
        remaining = target_epoch - clock()
        if remaining <= 0:
            return
        sleep(min(remaining, 1.0))


# --------------------------------------------------------------------------- #
# Generator-reported instants
# --------------------------------------------------------------------------- #


def parse_injection_markers(text: str) -> dict[str, float]:
    """Pull ``INJECTION <id> <phase> <epoch>`` lines out of generator output.

    Returns ``{"onset": epoch, "recovery": epoch}`` for whatever is present.
    The last marker of each phase wins, so a shard that logged progress lines
    around them parses the same as one that did not.
    """
    found: dict[str, float] = {}
    for match in _MARKER_RE.finditer(text):
        found[match.group("phase")] = float(match.group("epoch"))
    return found


def resolve_injection(
    plan: InjectionPlan | None,
    timed: InjectionOutcome | None,
    load_stdout: Sequence[str],
    *,
    dry_run: bool = False,
    load_start_epoch: float | None = None,
) -> InjectionOutcome | None:
    """Produce the final outcome for a run, merging the generator's own
    reported instants into a pending plan.

    Called once per run, after the load has finished. A ``command``-mechanism
    outcome passes through unchanged -- it already has its instants.
    """
    if plan is None:
        return None
    if plan.mechanism != _GENERATOR:
        return timed

    if dry_run:
        start = load_start_epoch if load_start_epoch is not None else 0.0
        return InjectionOutcome(
            plan=plan,
            onset_epoch_seconds=start + plan.onset_seconds,
            recovery_epoch_seconds=start + plan.onset_seconds + plan.duration_seconds,
            source="synthetic (dry-run: no publisher ran, so nothing stopped publishing)",
            detail=plan.detail,
        )

    markers: dict[str, float] = {}
    for stdout in load_stdout:
        markers.update(parse_injection_markers(stdout))

    if "onset" not in markers:
        return _failed(
            plan,
            f"no {INJECTION_MARKER_PREFIX} onset marker in any load generator's output: the "
            f"droppable publisher shard never reported stopping, so this degradation run's "
            f"degradation cannot be shown to have happened. Check that the queue generator "
            f"actually started (a missing emqtt_bench binary exits 127 before publishing "
            f"anything)",
        )

    onset = markers["onset"]
    recovery = markers.get("recovery")
    detail = f"{plan.detail}; timed by the publisher shard that actually stopped"
    if recovery is None:
        detail = (
            f"{plan.detail}; onset reported by the publisher shard, but it never reported "
            f"resuming -- the shard was killed or exited during its own blackout, so the "
            f"post-recovery part of this run carries less load than the scenario asked for"
        )
    return InjectionOutcome(
        plan=plan,
        onset_epoch_seconds=onset,
        recovery_epoch_seconds=recovery,
        source="generator",
        detail=detail,
    )


def shard_flags(plan: InjectionPlan | None, *, droppable: bool) -> list[str]:
    """The extra ``invoke.sh`` arguments for one queue-generator shard.

    Kept here rather than in ``run.py`` so the flags and the plan that gives
    them meaning stay in one file: the rate scale and the blackout window are
    two halves of one statement about what fraction of devices drop out.
    """
    if plan is None or plan.type != "device_dropout" or plan.target_fraction is None:
        return []
    fraction = plan.target_fraction
    if droppable:
        return [
            "--rate-scale", f"{fraction:g}",
            # Disjoint device-instance space, so the two shards are different
            # devices rather than the same devices publishing twice: emqtt-bench
            # expands %i into both the client id and the topic, so shifting the
            # start number shifts both together.
            "--instance-offset", "10000",
            "--blackout-start", f"{plan.onset_seconds:g}",
            "--blackout-seconds", f"{plan.duration_seconds:g}",
            "--injection-id", plan.injector_id,
        ]
    return ["--rate-scale", f"{1.0 - fraction:g}", "--instance-offset", "0"]


# --------------------------------------------------------------------------- #
# The instant a reaction is measured against
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Stimulus:
    """The moment the thing the platform must react to occurred.

    ``reaction_time`` needs one instant, and a scenario can supply it in two
    quite different ways. A **degradation** scenario supplies it by injecting
    something, and the instant is *observed* -- the publisher says when it
    stopped, or ``tc`` says when it returned. A **burst** scenario supplies
    it by stepping the arrival rate, and the instant is *derived* from the
    declared profile, because the step is a property of the load shape rather
    than an event anybody timestamps.

    Both are legitimate stimuli and the pre-registered
    ``H2-reaction-time-beats-strongest-reactive`` criterion names one of each.
    Collapsing them into "the injection instant" would have left every burst
    run with no metric at all, quietly halving the evidence for that
    criterion. So they are one concept with two provenances, and ``source``
    says which every time -- ``"derived"`` is never allowed to read as
    ``"observed"``.
    """

    epoch_seconds: float | None
    source: str
    detail: str


def first_burst_onset_seconds(profile: Mapping[str, Any] | None, duration_seconds: float) -> float | None:
    """Seconds from the start of load to the first burst's step up.

    Mirrors the stage arithmetic in ``experiments/configs/k6/burst.js``
    (``baselineSegment = floor(baselineTotal / (BURST_COUNT + 1))``) because
    that script is what actually produces the step. The duplication is
    deliberate and pinned by a test: the alternative is parsing JavaScript,
    and the alternative to *that* is a derived instant that silently stops
    matching the load it claims to describe.
    """
    if profile and profile.get("type") == "burst_ramp":
        # Campaign 2: the first cycle's ramp starts at first_onset_seconds.
        try:
            return float(int(profile["first_onset_seconds"]))
        except (KeyError, TypeError, ValueError):
            return None
    if not profile or profile.get("type") != "burst":
        return None
    try:
        burst_count = int(profile["burst_count"])
        burst_seconds = float(profile["burst_duration_seconds"])
    except (KeyError, TypeError, ValueError):
        return None
    if burst_count < 1 or burst_seconds <= 0:
        return None
    baseline_total = float(duration_seconds) - burst_count * burst_seconds
    if baseline_total <= 0:
        return None
    return float(int(baseline_total // (burst_count + 1)))


def resolve_stimulus(
    scenario: ScenarioDef,
    *,
    injection: InjectionOutcome | None,
    load_start_epoch: float,
) -> Stimulus:
    """What, if anything, this run asked the platform to react to."""
    if injection is not None and injection.onset_epoch_seconds is not None:
        return Stimulus(
            epoch_seconds=injection.onset_epoch_seconds,
            source="injection",
            detail=(
                f"{injection.plan.injector_id} injected at {injection.onset_epoch_seconds:.3f}, "
                f"timed by {injection.source}"
            ),
        )
    if injection is not None:
        return Stimulus(
            epoch_seconds=None,
            source="unavailable",
            detail=f"this run's injection did not take effect: {injection.detail}",
        )

    offset = first_burst_onset_seconds(scenario.arrival_rate_profile, scenario.duration_seconds)
    if offset is not None:
        return Stimulus(
            epoch_seconds=load_start_epoch + offset,
            source="derived",
            detail=(
                f"first burst step at t+{offset:.0f}s, DERIVED from the scenario's own burst "
                f"profile and the instant the load phase opened -- not observed. It assumes the "
                f"generator began with the window, which costs about a second of generator "
                f"start-up against a {offset:.0f}s offset and an observable sampled every scrape"
            ),
        )

    return Stimulus(
        epoch_seconds=None,
        source="unavailable",
        detail=(
            f"scenario {scenario.id!r} neither injects a degradation nor steps its arrival rate, "
            f"so there is nothing for the platform to react TO and no reaction to time"
        ),
    )


def describe(plan: InjectionPlan | None) -> str:
    """One human-readable line, for the campaign's stderr chatter."""
    if plan is None:
        return "no degradation injector"
    commands = "; ".join(shlex.join(c) for c in plan.onset_commands) or "(carried by the load generator)"
    return (
        f"{plan.injector_id} ({plan.type}, {plan.mechanism}): t+{plan.onset_seconds:g}s for "
        f"{plan.duration_seconds:g}s -- {commands}"
    )
