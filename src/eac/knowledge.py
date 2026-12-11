"""The K in MAPE-K: per-interface targets, the twin graph, and controller state.

Governing doc: docs/design.md#the-eac-as-a-mape-k-loop ("Knowledge = the twin
graph (Redis) + targets"). This module holds a Python-native stand-in for that
knowledge base: no Redis, no cluster read-back — the EAC treats its own last
commanded state (mode, replicas, tier) as the source of truth for intent, and
records observation history it needs for cool-down, sustained-condition
timers and flap detection.

Nothing here performs I/O or reads the wall clock. Every method that needs
"now" takes it as an explicit argument, supplied by loop.py from an injectable
:class:`ktwin_common.timeutil.Clock`. That is what keeps the policy core
(this module + analyse.py + plan.py) pure and unit-testable without a cluster.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

__all__ = [
    "ActionRecord",
    "ForecastState",
    "InterfaceState",
    "InterfaceTargets",
    "Knowledge",
    "KnowledgeError",
    "PolicyConfig",
]

_ALLOWED_MODE_VALUES = frozenset({"serverless", "microservice"})


class KnowledgeError(ValueError):
    """Raised when a config dict fails validation."""


@dataclass(frozen=True)
class InterfaceTargets:
    """Per-Twin-Interface setpoints (docs/design.md#the-odte-metric-made-concrete).

    ``odte_target`` and ``desired_timeliness_td`` (T_d) are declared per twin
    from its nominal update period (ADR-0005 §Decision 4), not tuned to
    flatter the system.
    """

    interface: str
    odte_target: float
    desired_timeliness_td: float
    min_replicas: int
    max_replicas: int
    latency_critical: bool = False
    allowed_modes: frozenset[str] = field(default_factory=lambda: frozenset(_ALLOWED_MODE_VALUES))
    queue_name: str | None = None
    queue_vhost: str = "/"
    # One replica's measured capacity in events/s (campaign 2: from the
    # capacity pilot). The predictive rule sizes replicas as
    # ceil(forecast / capacity_hz); without it that rule falls back to the
    # global forecast_prescale_threshold.
    capacity_hz: float | None = None
    # The serverless form's Knative maxScale (spec.service.autoScaling.maxScale
    # on the Twin Interface). ADR-0039: serverless is exhausted when its ready
    # pods reach it. 20 is what every overlay renders (ADR-0038: "maxScale
    # stays 20"); a config that renders another value must state it here.
    serverless_max_scale: int = 20

    def __post_init__(self) -> None:
        if self.serverless_max_scale < 1:
            raise KnowledgeError(
                f"{self.interface}: serverless_max_scale must be >= 1, got {self.serverless_max_scale}"
            )
        if self.capacity_hz is not None and self.capacity_hz <= 0:
            raise KnowledgeError(f"{self.interface}: capacity_hz must be > 0 when set, got {self.capacity_hz}")
        if not (0.0 < self.odte_target <= 1.0):
            raise KnowledgeError(
                f"{self.interface}: odte_target must be in (0, 1], got {self.odte_target}"
            )
        if self.desired_timeliness_td <= 0.0:
            raise KnowledgeError(
                f"{self.interface}: desired_timeliness_td must be > 0, got {self.desired_timeliness_td}"
            )
        if self.min_replicas < 0:
            raise KnowledgeError(f"{self.interface}: min_replicas must be >= 0")
        if self.max_replicas < self.min_replicas:
            raise KnowledgeError(
                f"{self.interface}: min_replicas ({self.min_replicas}) > max_replicas "
                f"({self.max_replicas})"
            )
        unknown = set(self.allowed_modes) - _ALLOWED_MODE_VALUES
        if unknown:
            raise KnowledgeError(f"{self.interface}: unknown allowed_modes {sorted(unknown)}")
        if not self.allowed_modes:
            raise KnowledgeError(f"{self.interface}: allowed_modes must not be empty")
        if self.latency_critical and "microservice" not in self.allowed_modes:
            # Cold starts are inside the published ODTE metric by definition
            # (ADR-0005 Eq. 2) — a latency-critical interface that can never
            # run as a microservice can never meet a tight T_d. Contradictory
            # config, rejected at load time rather than discovered at runtime.
            raise KnowledgeError(
                f"{self.interface}: latency_critical but allowed_modes excludes 'microservice'"
            )


@dataclass
class ActionRecord:
    """One executed action, kept for cool-down lookups and audit."""

    kind: str
    timestamp: float
    detail: str = ""


@dataclass
class ForecastState:
    """Last forecaster reading for an interface (monitor.py's ForecastSample, retained)."""

    value: float | None
    lower: float | None
    upper: float | None
    horizon_seconds: float | None
    observed_at: float


@dataclass
class InterfaceState:
    """Mutable controller-owned state for one Twin Interface.

    ``mode``/``replicas``/``tier`` are the EAC's own record of the intent it
    last commanded, seeded from config and updated by
    :meth:`Knowledge.record_action`. Since 07/11/2026 ``mode`` is also read
    back from the cluster each pass (:meth:`Knowledge.reconcile_mode`).
    """

    mode: str = "serverless"
    tier: str = "cloud"
    replicas: int = 0
    # The Knative min-scale the EAC last set on the serving revision
    # (ADR-0034, ADR-0035): 0 lets the twin scale to zero. apply.sh resets
    # every revision's floor to its template's before every run.
    warm_floor: int = 0
    breach_since: float | None = None
    high_load_since: float | None = None
    # Arrivals above one replica's capacity, continuously (ADR-0034). Kept
    # for reporting; no longer a switch trigger (ADR-0039 Decision 3).
    steady_load_since: float | None = None
    # Serverless observed exhausted AND the twin behind, continuously
    # (ADR-0039 Decision 3): the only non-latency-critical switch condition.
    exhausted_behind_since: float | None = None
    comfortable_since: float | None = None
    queue_history: list[tuple[float, int]] = field(default_factory=list)
    history: list[ActionRecord] = field(default_factory=list)

    def last_action_time(self, kind: str) -> float | None:
        for record in reversed(self.history):
            if record.kind == kind:
                return record.timestamp
        return None


@dataclass
class PolicyConfig:
    """Global thresholds for plan.py, overridable per deployment via config.

    Defaults are conservative starting points for a rule/threshold baseline
    (docs/design.md#the-entanglement-aware-controller-eac, "start simple").
    None is tuned against an outcome. Campaign 2's timers (05/10/2026) are
    derived from the instrument and the switch mechanism, not from results:

    - sustained_breach_seconds 60: four ticks at a 15 s period, so a single
      noisy tick never switches, and short enough to act inside a 90 s hold.
      Campaign 1's 300 s equalled the collector's warm-up and could act
      only at the moment a 300 s disruption ended.
    - mode_switch_min_interval_seconds 300: longer than one cutover plus the
      drain grace period (about 132 s + 120 s observed), so a switch is
      finished before another may start.
    - revert_dwell_seconds 600: about twice that, and shorter than an
      1800 s run, so a revert can happen within a run (it could not at
      campaign 1's 1800 s).
    - control_timeliness_window_seconds 60 with at least 10 observations:
      the timeliness the controller acts on, at each interface's own T_d.

    Campaign 4 (ADR-0038, ADR-0039):

    - target_utilisation (rho*) 0.70, Knative's own default target
      utilisation, not derived from any result: every floor the controller
      sets, and the release guard, is ceil(arrivals / (capacity_hz x rho*)).
    - switch_sustain_seconds 120: two consecutive control-timeliness windows
      (2 x 60 s) of serverless exhausted and the twin behind before a switch.
    - quota_pod_cpu_cores 0.275: the full CPU request of one serverless twin
      pod, 250m for the twin container (ADR-0038 Decision 6) plus 25m for
      Knative's queue-proxy (its default request, verified live 07/11/2026),
      which is what the quota charges a serverless pod (ADR-0040 Decision
      4). A quota with less free CPU than this cannot admit another
      serverless twin pod, which is how a quota rejection is observed.
      Until 07/11/2026 this was 0.25, the twin container alone, so with
      0.25 to 0.275 cores free the quota already refused the next pod while
      the controller still read headroom.
    """

    hysteresis_band: float = 0.02
    scale_step: int = 1
    replica_cooldown_seconds: float = 60.0
    placement_cooldown_seconds: float = 180.0
    mode_switch_min_interval_seconds: float = 300.0
    sustained_breach_seconds: float = 60.0
    high_load_queue_threshold: int = 500
    # ADR-0034's steady-load switch window. ADR-0039 Decision 3 removed that
    # trigger; the value is kept only because campaign 3's registered plan
    # and its tests quote it. It switches nothing. Was: equal to
    # revert_dwell_seconds: a switch is only worth its cutover for load that
    # lasts at least as long as the soonest a revert could undo it.
    steady_load_seconds: float = 600.0
    drain_time_threshold_seconds: float = 60.0
    revert_dwell_seconds: float = 600.0
    # How long an interface must be comfortable before a replica floor the
    # controller raised is released one step (the scale-in counterpart of
    # SetReplicas, which campaign 1 lacked: floors only ratcheted up).
    replica_release_dwell_seconds: float = 120.0
    control_timeliness_window_seconds: float = 60.0
    control_min_observations: int = 10
    # Bound on InterfaceState.history; NoAction is never recorded.
    max_history: int = 50
    revert_odte_headroom: float = 0.05
    revert_load_threshold: int = 50
    forecast_prescale_threshold: float = 50.0
    forecast_prescale_max_horizon_seconds: float = 120.0
    placement_enabled: bool = False
    # Whether this deployment's EAC is allowed to pre-scale from the
    # forecaster at all -- what separates the `ours-rule` and
    # `ours-predictive` arms (docs/evaluation.md Baselines #6/#7).
    #
    # ADDED 12/09/2026, while building src/manifests/overlays/. Before it,
    # the only thing making an arm "rule" rather than "predictive" was the
    # forecaster not being deployed, so `_rule_forecast_prescale` found
    # `assessment.forecast_value is None` and never fired. That works
    # exactly as long as nobody leaves a forecaster running -- and
    # docs/evaluation.md's own A/B/B/A interleaving means the campaign
    # switches between these two arms repeatedly, on the same cluster,
    # within one block. A forecaster surviving a teardown would silently
    # turn a rule run predictive, and the run record would look perfectly
    # valid. The arm is now declared, not inferred from what happens to be
    # running.
    forecast_enabled: bool = True
    # ADR-0038 Decision 1 / ADR-0039 Decision 2.
    target_utilisation: float = 0.70
    # ADR-0039 Decision 3: how long exhausted-and-behind must hold.
    switch_sustain_seconds: float = 120.0
    # ADR-0039 Decision 3's quota arm (see the class docstring).
    quota_pod_cpu_cores: float = 0.275
    staleness_seconds: float = 90.0
    queue_trend_epsilon: int = 5
    queue_history_maxlen: int = 5

    def __post_init__(self) -> None:
        for name in (
            "hysteresis_band",
            "replica_cooldown_seconds",
            "placement_cooldown_seconds",
            "mode_switch_min_interval_seconds",
            "sustained_breach_seconds",
            "steady_load_seconds",
            "drain_time_threshold_seconds",
            "revert_dwell_seconds",
            "replica_release_dwell_seconds",
            "control_timeliness_window_seconds",
            "revert_odte_headroom",
            "forecast_prescale_max_horizon_seconds",
            "staleness_seconds",
            "switch_sustain_seconds",
            "quota_pod_cpu_cores",
        ):
            if getattr(self, name) < 0:
                raise KnowledgeError(f"policy.{name} must be >= 0, got {getattr(self, name)}")
        if not (0.0 < self.target_utilisation <= 1.0):
            raise KnowledgeError(f"policy.target_utilisation must be in (0, 1], got {self.target_utilisation}")
        if self.scale_step <= 0:
            raise KnowledgeError("policy.scale_step must be > 0")
        if self.control_min_observations < 1:
            raise KnowledgeError("policy.control_min_observations must be >= 1")
        if self.max_history < 1:
            raise KnowledgeError("policy.max_history must be >= 1")
        if self.queue_history_maxlen < 2:
            raise KnowledgeError("policy.queue_history_maxlen must be >= 2 (need a previous sample)")


@dataclass
class Knowledge:
    """The shared knowledge base: targets, twin graph, and controller state."""

    targets: dict[str, InterfaceTargets]
    graph: dict[str, list[str]]
    state: dict[str, InterfaceState]
    forecasts: dict[str, ForecastState] = field(default_factory=dict)
    config: PolicyConfig = field(default_factory=PolicyConfig)

    @classmethod
    def from_config(cls, config: Mapping[str, Any]) -> "Knowledge":
        """Build a :class:`Knowledge` from a JSON-loadable dict.

        See the module docstring in ``eac/__main__.py`` for the on-disk shape;
        the short version:

            {"interfaces": {name: {odte_target, desired_timeliness_td,
                                    min_replicas, max_replicas,
                                    latency_critical, allowed_modes, ...}},
             "graph": {name: [instance_id, ...]},
             "policy": {...PolicyConfig overrides...}}

        ``__main__.py`` passes the *whole* CLI config file here (it also has
        ``prometheus``/``rabbitmq``/``forecaster``/``kubernetes``/
        ``period_seconds``/``jitter_seconds`` sections consumed elsewhere for
        building the I/O adapters), so top-level keys outside those two sets
        are rejected as likely typos, but the I/O sections are tolerated
        rather than treated as errors here.
        """
        known_extra = {"prometheus", "rabbitmq", "forecaster", "kubernetes", "period_seconds", "jitter_seconds"}
        unknown_top = set(config) - {"interfaces", "graph", "policy"} - known_extra
        if unknown_top:
            raise KnowledgeError(f"unknown top-level config keys {sorted(unknown_top)}")

        interfaces_cfg = config.get("interfaces")
        if not interfaces_cfg:
            raise KnowledgeError("config must declare at least one interface under 'interfaces'")

        policy = _build_policy(config.get("policy", {}))

        targets: dict[str, InterfaceTargets] = {}
        state: dict[str, InterfaceState] = {}
        for name, raw in interfaces_cfg.items():
            targets[name], state[name] = _build_interface(name, raw)

        graph_cfg = config.get("graph", {})
        unknown_graph = set(graph_cfg) - set(targets)
        if unknown_graph:
            raise KnowledgeError(f"graph references undeclared interfaces {sorted(unknown_graph)}")
        graph: dict[str, list[str]] = {name: list(graph_cfg.get(name, [])) for name in targets}

        return cls(targets=targets, graph=graph, state=state, config=policy)

    # -- cool-down / audit -------------------------------------------------

    def reconcile_mode(self, interface: str, status: Any) -> Any:
        """Align the EAC's idea of the mode with the cluster (07/11/2026).

        ``status`` is execute.ModeStatus. The EAC used to assume its own
        SwitchMode took effect. Under operator patch 0009 a switch can time
        out: the operator deletes the target form and the old one keeps
        serving, while ``spec.executionMode`` still names the target. Then:

        - the serving form becomes this state's mode, so rules gated on the
          mode (SetReplicas, the switch rules) act on what actually runs;
        - a SwitchMode back to the serving form is returned, for the caller to
          execute like any other action, so the spec matches what serves and
          the switch cooldown starts (a retry is a new switch, not a loop).

        A switch still in progress (spec and observed differ, no timeout)
        keeps the EAC's intent. Unknown or missing values change nothing.
        Returns the corrective action or None. Imported lazily to keep
        knowledge.py free of plan.py at import time.
        """
        valid = ("serverless", "microservice")
        if interface not in self.state or status is None or status.observed_mode not in valid:
            return None
        state = self.state[interface]
        if status.spec_mode == status.observed_mode:
            state.mode = status.observed_mode
            return None
        if status.cutover_timed_out and status.spec_mode in valid:
            from .plan import SwitchMode

            state.mode = status.spec_mode  # record_action flips it to the serving form
            floor = state.replicas if status.observed_mode == "microservice" else state.warm_floor
            return SwitchMode(
                interface=interface,
                from_mode=status.spec_mode,
                to_mode=status.observed_mode,
                reason=(
                    f"cutover to {status.spec_mode} timed out (operator condition CutoverTimeout); "
                    f"spec realigned to the serving {status.observed_mode} form"
                ),
                cutover_replicas=max(1, int(floor or 1)),
            )
        return None

    def record_action(self, action: Any, now: float) -> None:
        """Record an executed action and update the EAC's own intent state.

        ``action`` is one of plan.py's Action dataclasses. Takes ``now``
        explicitly — never reads the clock itself.
        """
        if action.kind == "NoAction":
            # Holding state is not an action: recording it every tick grew the
            # history without bound and told cooldowns nothing (05/10/2026).
            return
        interface_state = self.state[action.interface]
        interface_state.history.append(ActionRecord(kind=action.kind, timestamp=now, detail=action.reason))
        del interface_state.history[:-self.config.max_history]
        if action.kind == "SetReplicas":
            interface_state.replicas = action.target_replicas
        elif action.kind == "SetWarmFloor":
            interface_state.warm_floor = action.min_scale
        elif action.kind == "SwitchMode":
            interface_state.mode = action.to_mode
            # ADR-0039 Decision 4: the operator renders the switch's
            # cutover_replicas as the target form's floor (the microservice
            # ScaledObject's minReplicaCount, or the serverless form's
            # min-scale), so that is the floor the controller now holds and
            # may later release. The old form's floor does not carry over.
            floor = getattr(action, "cutover_replicas", None)
            if action.to_mode == "microservice":
                interface_state.warm_floor = 0
                if floor is not None:
                    interface_state.replicas = floor
            else:
                interface_state.warm_floor = floor if floor is not None else 0
        elif action.kind == "SetPlacement":
            interface_state.tier = action.tier

    def last_action_time(self, interface: str, kind: str) -> float | None:
        return self.state[interface].last_action_time(kind)

    # -- condition timers (sustained breach / sustained load / dwell) -----

    def update_condition_timers(
        self,
        interface: str,
        *,
        breaching: bool,
        high_load: bool,
        comfortable: bool,
        now: float,
        steady_load: bool = False,
        exhausted_behind: bool = False,
    ) -> None:
        """Debounce five boolean conditions into "since" timestamps.

        plan.py reads ``now - breach_since`` etc. to implement the
        sustained-breach mode switch and the asymmetric revert dwell time
        (docs/design.md#the-entanglement-aware-controller-eac). Called once
        per reconcile from loop.py with booleans computed by analyse.py; a
        condition that stops holding resets its timer, so only a *continuous*
        run counts as "sustained".
        """
        interface_state = self.state[interface]
        interface_state.breach_since = _debounce(interface_state.breach_since, breaching, now)
        interface_state.high_load_since = _debounce(interface_state.high_load_since, high_load, now)
        interface_state.comfortable_since = _debounce(interface_state.comfortable_since, comfortable, now)
        interface_state.steady_load_since = _debounce(interface_state.steady_load_since, steady_load, now)
        interface_state.exhausted_behind_since = _debounce(
            interface_state.exhausted_behind_since, exhausted_behind, now
        )

    # -- observation history (queue trend, forecast) -----------------------

    def record_observation(
        self,
        interface: str,
        *,
        collected_at: float,
        backlog: int | None,
        forecast: ForecastState | None,
    ) -> None:
        """Append the latest queue sample and forecast reading.

        ``backlog`` is ready plus unacknowledged messages (ADR-0039 Decision
        1): with Trigger parallelism 100 the backlog sits unacknowledged, so
        a history of ``messages_ready`` alone never rose.

        Called *after* analyse.py has read the previous history, so the
        trend/drain-time estimate in the same reconcile compares "then" to
        "now" rather than "now" to itself.
        """
        interface_state = self.state[interface]
        if backlog is not None:
            interface_state.queue_history.append((collected_at, backlog))
            maxlen = self.config.queue_history_maxlen
            if len(interface_state.queue_history) > maxlen:
                del interface_state.queue_history[: len(interface_state.queue_history) - maxlen]
        if forecast is not None:
            self.forecasts[interface] = forecast


def _debounce(since: float | None, condition: bool, now: float) -> float | None:
    if condition:
        return since if since is not None else now
    return None


def _build_policy(raw: Mapping[str, Any]) -> PolicyConfig:
    valid_fields = {f for f in PolicyConfig.__dataclass_fields__}
    unknown = set(raw) - valid_fields
    if unknown:
        raise KnowledgeError(f"unknown policy config keys {sorted(unknown)}")
    return PolicyConfig(**raw)


def _build_interface(name: str, raw: Mapping[str, Any]) -> tuple[InterfaceTargets, InterfaceState]:
    raw = dict(raw)
    initial_mode = raw.pop("initial_mode", "serverless")
    initial_tier = raw.pop("initial_tier", "cloud")
    initial_replicas = raw.pop("initial_replicas", None)
    allowed_modes = raw.pop("allowed_modes", list(_ALLOWED_MODE_VALUES))
    try:
        targets = InterfaceTargets(
            interface=name,
            allowed_modes=frozenset(allowed_modes),
            **raw,
        )
    except TypeError as exc:
        raise KnowledgeError(f"{name}: {exc}") from exc

    if initial_mode not in targets.allowed_modes:
        raise KnowledgeError(f"{name}: initial_mode {initial_mode!r} not in allowed_modes")
    replicas = initial_replicas if initial_replicas is not None else targets.min_replicas
    if not (targets.min_replicas <= replicas <= targets.max_replicas):
        raise KnowledgeError(f"{name}: initial_replicas {replicas} outside [min,max] replicas")

    state = InterfaceState(mode=initial_mode, tier=initial_tier, replicas=replicas)
    return targets, state
