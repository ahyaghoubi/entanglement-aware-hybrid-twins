"""The reconcile loop: Monitor -> Analyse -> Plan -> Execute -> record in Knowledge.

Governing doc: docs/design.md#the-eac-as-a-mape-k-loop. This module is the
only place in the package that does real orchestration (I/O + clock); the
policy core it drives (knowledge.py, analyse.py, plan.py) stays pure.

evaluation.md's H5 requires "controller overhead ... reported separately so
net savings are honest" — :class:`Controller` exposes
``eac_reconcile_seconds`` precisely so that overhead is measurable, not
asserted.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass
from typing import Callable

from ktwin_common.httpclient import HttpError
from ktwin_common.promtext import Registry
from ktwin_common.timeutil import Clock
from ktwin_common.logs import get_logger

from . import analyse, monitor
from .execute import Executor, action_fields
from .knowledge import Knowledge
from .plan import Action, NoAction, SetPlacement, SetReplicas, SetWarmFloor, SwitchMode, plan as plan_actions

__all__ = ["ACTION_KINDS", "Controller", "EacRuntime"]

_log = get_logger(__name__)

# Every action kind plan.py can emit; each (kind, interface) counter series is
# created at 0 on start-up (ADR-0039 Decision 6).
ACTION_KINDS = tuple(k.kind for k in (SetReplicas, SetWarmFloor, SwitchMode, SetPlacement, NoAction))


@dataclass
class EacRuntime:
    """Everything one reconcile needs: the I/O adapters, Knowledge and a Clock."""

    prometheus: monitor.PrometheusClient
    knowledge: Knowledge
    executor: Executor
    clock: Clock
    rabbitmq: monitor.RabbitMqClient | None = None
    forecaster: monitor.ForecasterClient | None = None


class Controller:
    """Owns one :class:`EacRuntime` and the controller's own Prometheus metrics."""

    def __init__(self, runtime: EacRuntime, registry: Registry | None = None) -> None:
        self._rt = runtime
        self.registry = registry or Registry()
        self.reconciles_total = self.registry.counter(
            "eac_reconciles_total", "Number of completed MAPE-K reconcile passes."
        )
        self.actions_total = self.registry.counter(
            "eac_actions_total",
            "Actions emitted by the plan step, by kind and interface.",
            labelnames=("kind", "interface"),
        )
        self.action_apply_failed_total = self.registry.counter(
            "eac_action_apply_failed_total",
            "Actions the plan step emitted but the executor failed to apply "
            "(e.g. the target Twin Interface/ScaledObject does not exist yet), by kind and interface.",
            labelnames=("kind", "interface"),
        )
        self.reconcile_seconds = self.registry.histogram(
            "eac_reconcile_seconds",
            "Wall-clock duration of one reconcile pass (controller overhead, evaluation.md H5).",
            buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0),
        )
        self.source_breach_total = self.registry.counter(
            "eac_source_breach_total",
            "Ticks with ODTE below target but timeliness met and no backlog: a source-side "
            "deficit the controller deliberately does not act on.",
            labelnames=("interface",),
        )
        self.stale_metrics_total = self.registry.counter(
            "eac_stale_metrics_total",
            "Reconciles where an interface's metrics were stale (fail-safe hold).",
            labelnames=("interface",),
        )
        self.burst_guard_active = self.registry.gauge(
            "eac_burst_guard_active",
            "1 if the burst guard is currently suspending forecast-driven pre-scaling, else 0.",
            labelnames=("interface",),
        )
        # The controller is the only component that sees queue depth and the
        # commanded mode together, so it exports both: the Grafana panels in
        # src/manifests/platform/ need them, and H2's reaction time is read off
        # the mode series against the ODTE series.
        self.queue_depth_messages = self.registry.gauge(
            "eac_queue_depth_messages",
            "Backlog on the interface's queue at the last reconcile: ready plus unacknowledged "
            "messages (ADR-0039 Decision 1; messages ready only until 07/11/2026), from the "
            "RabbitMQ management API.",
            labelnames=("interface",),
        )
        self.execution_mode = self.registry.gauge(
            "eac_execution_mode",
            "1 for the interface's commanded execution mode, 0 for every other mode. "
            "This is intent (ADR-0004: the EAC expresses intent, the operator renders it); "
            "the operator's own status field reports what is actually running.",
            labelnames=("interface", "mode"),
        )
        self.target_replicas = self.registry.gauge(
            "eac_target_replicas",
            "Replica count most recently commanded by the controller.",
            labelnames=("interface",),
        )
        self.warm_floor = self.registry.gauge(
            "eac_warm_floor",
            "Knative min-scale most recently commanded for the serverless form (ADR-0034); "
            "0 lets the twin scale to zero.",
            labelnames=("interface",),
        )
        self._initialise_counter_series()

    def _initialise_counter_series(self) -> None:
        """Create every counter series at 0 before the first reconcile.

        A Prometheus counter series that first appears at 1 is its own
        baseline, so ``increase()`` over a run missed the first action of
        each kind: campaign 3's records counted about one SwitchMode where
        the mode gauge showed two (campaign-4-findings item 46).
        """
        for interface in self._rt.knowledge.targets:
            for kind in ACTION_KINDS:
                labels = {"kind": kind, "interface": interface}
                self.actions_total.inc(labels, 0.0)
                self.action_apply_failed_total.inc(labels, 0.0)
            self.source_breach_total.inc({"interface": interface}, 0.0)
            self.stale_metrics_total.inc({"interface": interface}, 0.0)

    def reconcile_once(self) -> list[Action]:
        """Run exactly one Monitor -> Analyse -> Plan -> Execute -> record pass."""
        start = self._rt.clock.now()

        snapshot = monitor.collect_snapshot(
            self._rt.prometheus, self._rt.rabbitmq, self._rt.forecaster, self._rt.knowledge, self._rt.clock
        )
        assessments = analyse.assess(snapshot, self._rt.knowledge)
        now = self._rt.clock.now()

        for interface, assessment in assessments.items():
            self._rt.knowledge.update_condition_timers(
                interface,
                # Platform-side breaches only (05/10/2026): a reliability-only
                # ODTE deficit is a silent source, and switching for it adds
                # cost with no gain (analyse.Assessment.source_side_breach).
                breaching=assessment.platform_breaching,
                high_load=assessment.load_high,
                comfortable=assessment.comfortable,
                steady_load=assessment.steady_load,
                # ADR-0039 Decision 3: the switch condition, debounced here
                # so plan.py can require it for switch_sustain_seconds.
                exhausted_behind=(not assessment.stale and assessment.serverless_exhausted and assessment.behind),
                now=now,
            )
            if assessment.stale:
                self.stale_metrics_total.inc({"interface": interface})
            if assessment.source_side_breach:
                self.source_breach_total.inc({"interface": interface})
            self.burst_guard_active.set(
                1.0 if assessment.burst_guard_active else 0.0, {"interface": interface}
            )

        # Read back what the cluster actually serves before planning
        # (07/11/2026): a switch the operator abandoned after its cutover
        # timeout must not leave the EAC planning for a form that is not
        # running. The corrective action goes through the normal apply path.
        corrective = self._reconcile_modes()
        self._apply_actions(corrective, assessments, now)

        actions = corrective + plan_actions(assessments, self._rt.knowledge, now)
        self._apply_actions(actions[len(corrective):], assessments, now)

        if self._rt.forecaster is not None and self._rt.knowledge.config.forecast_enabled:
            for interface, obs in snapshot.interfaces.items():
                rate = obs.queue.publish_rate if obs.queue is not None else None
                if rate is None:
                    continue
                try:
                    self._rt.forecaster.observe(interface, rate, snapshot.collected_at)
                except HttpError as exc:
                    # 422 for an interface this forecaster does not serve is
                    # expected and harmless; anything else is logged, never fatal.
                    _log.debug("forecaster_observe_failed", extra={"interface": interface, "error": repr(exc)})

        for interface, obs in snapshot.interfaces.items():
            forecast_state = (
                monitor.to_knowledge_forecast(obs.forecast, snapshot.collected_at)
                if obs.forecast is not None
                else None
            )
            backlog = obs.queue.backlog if obs.queue is not None else None
            self._rt.knowledge.record_observation(
                interface,
                collected_at=snapshot.collected_at,
                backlog=backlog,
                forecast=forecast_state,
            )
            if backlog is not None:
                self.queue_depth_messages.set(float(backlog), {"interface": interface})

        # Commanded state, exported after the actions of this pass were applied.
        for interface, targets in self._rt.knowledge.targets.items():
            state = self._rt.knowledge.state[interface]
            for mode in sorted(targets.allowed_modes):
                self.execution_mode.set(
                    1.0 if state.mode == mode else 0.0,
                    {"interface": interface, "mode": mode},
                )
            if state.replicas is not None:
                self.target_replicas.set(float(state.replicas), {"interface": interface})
            self.warm_floor.set(float(state.warm_floor), {"interface": interface})

        self.reconciles_total.inc()
        self.reconcile_seconds.observe(self._rt.clock.now() - start)
        _log.info("reconcile_complete", extra={"actions": len(actions)})
        return actions

    def _reconcile_modes(self) -> list[Action]:
        reader = getattr(self._rt.executor, "read_mode", None)
        if reader is None:  # DryRunExecutor and test doubles: intent only
            return []
        corrective: list[Action] = []
        for interface in self._rt.knowledge.targets:
            try:
                status = reader(interface)
            except HttpError as exc:
                _log.warning("mode_read_failed", extra={"interface": interface, "error": repr(exc)})
                continue
            action = self._rt.knowledge.reconcile_mode(interface, status)
            if action is not None:
                corrective.append(action)
        return corrective

    def _apply_actions(self, actions: list[Action], assessments: dict, now: float) -> None:
        for action in actions:
            try:
                self._rt.executor.apply(action)
            except HttpError as exc:
                # Isolated the same way monitor.py isolates each Monitor
                # source's own failures: a target resource legitimately not
                # existing yet (e.g. plan.py decided to patch a ScaledObject
                # for an interface still in serverless mode, so it has none)
                # must not crash the whole reconcile loop, and must not be
                # recorded into Knowledge as if it had actually happened --
                # a phantom "recent action" would wrongly start a
                # hysteresis/cooldown timer for a change that never took
                # effect. Left for the next reconcile to retry.
                _log.warning(
                    "action_apply_failed",
                    extra={"kind": action.kind, "interface": action.interface, "error": repr(exc)},
                )
                self.action_apply_failed_total.inc({"kind": action.kind, "interface": action.interface})
                continue
            self.actions_total.inc({"kind": action.kind, "interface": action.interface})
            self._rt.knowledge.record_action(action, now)
            _log_action(action, assessments.get(action.interface), now)

    def run_forever(
        self,
        period_seconds: float,
        *,
        jitter_seconds: float = 0.0,
        iterations: int | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rand: Callable[[], float] = random.random,
    ) -> None:
        """Reconcile on a fixed period plus jitter, forever (or ``iterations`` times).

        Jitter avoids every EAC instance in a multi-interface deployment
        waking on the exact same tick. ``sleep``/``rand`` are injectable so
        this is exercisable in tests without really sleeping.
        """
        count = 0
        while iterations is None or count < iterations:
            self.reconcile_once()
            count += 1
            if iterations is not None and count >= iterations:
                break
            delay = period_seconds + (rand() * jitter_seconds if jitter_seconds else 0.0)
            sleep(delay)


# The assessment values that can trigger an action, logged with it.
_TRIGGER_FIELDS = (
    "odte",
    "control_timeliness",
    "arrival_rate",
    "backlog",
    "queue_ready",
    "queue_trend",
    "estimated_drain_seconds",
    "serverless_exhausted",
    "exhaustion_reason",
    "behind",
    "behind_reason",
    "serverless_ready_pods",
    "serverless_max_scale",
    "unschedulable_pods",
    "quota_free_cpu_cores",
    "quota_free_pods",
    "forecast_value",
    "burst_guard_active",
    "comfortable",
)


def _log_action(action: Action, assessment: analyse.Assessment | None, now: float) -> None:
    """One structured line per applied action (ADR-0039 Decision 6): time,
    kind, interface, reason and the values that triggered it. A NoAction is
    holding state, not an action, so it is logged at debug level only."""
    triggers: dict[str, object] = {}
    if assessment is not None:
        for name in _TRIGGER_FIELDS:
            value = getattr(assessment, name, None)
            if isinstance(value, float) and value != value:  # NaN never reaches the log
                value = None
            triggers[name] = value
    record = {
        "time": now,
        "kind": action.kind,
        "interface": action.interface,
        "reason": action.reason,
        **action_fields(action),
        "triggers": triggers,
    }
    if isinstance(action, NoAction):
        _log.debug("eac_action", extra=record)
    else:
        _log.info("eac_action", extra=record)
