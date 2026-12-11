"""Bounded sliding-window store and in-process T/R/A/ODTE computation.

ADR-0005 §3's implementation trick is a Prometheus histogram-plus-threshold
read (``T(T_d) = increase(bucket{le=T_d}) / increase(count)``); that is how
``/metrics`` exposes T so a Grafana panel works with no recording rules. This
module computes the *same* numbers in-process (used for ``/odte`` debugging
and the RQ1 validation harness) directly from the raw per-update observation
values, which is more direct than round-tripping through the Prometheus
histogram and gives an independent implementation to cross-check against.

Memory bound: every (twin_interface, twin_instance, direction) series holds a
``collections.deque`` of ``(receipt_time, value)`` pairs. Entries are dropped
only on :meth:`WindowStore.prune_all` (or a per-window ``prune``), not
proactively capped by length — so memory is bounded by
``window_seconds * arrival_rate`` per series, not by total events ever
received, *provided* something prunes regularly (the ``/metrics`` and
``/odte`` handlers both do). A deployment that never scrapes and never calls
``/odte`` would grow these deques without bound; this is a known limitation,
not a hidden one.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

__all__ = [
    "DT_TO_PT",
    "PT_TO_DT",
    "ODTEResult",
    "SeriesKey",
    "WindowStore",
]

PT_TO_DT = "pt_to_dt"
DT_TO_PT = "dt_to_pt"


@dataclass(frozen=True, order=True)
class SeriesKey:
    """Identifies one (twin_interface, twin_instance, direction) series."""

    twin_interface: str
    twin_instance: str
    direction: str


@dataclass(frozen=True)
class ODTEResult:
    """T/R/A/ODTE for one series over the current window (ADR-0005 Eqs. 4-6, 9-11).

    Any component may be ``None`` when it is genuinely undefined over an
    empty window (no observations for T, or zero DT->PT actions requested for
    R) — never a computed zero standing in for "no data". ``odte`` is
    ``None`` whenever any of its factors is ``None``.
    """

    timeliness: float | None
    reliability: float | None
    availability: float | None
    odte: float | None
    observation_count: int


class _ObservationWindow:
    """Sliding window of observation values (o_i) for one series."""

    def __init__(self, window_seconds: float) -> None:
        self._window_seconds = window_seconds
        self._entries: deque[tuple[float, float]] = deque()  # (receipt_time, value)

    def add(self, at: float, value: float) -> None:
        self._entries.append((at, value))

    def prune(self, now: float) -> None:
        cutoff = now - self._window_seconds
        while self._entries and self._entries[0][0] < cutoff:
            self._entries.popleft()

    def count(self) -> int:
        return len(self._entries)

    def count_at_most(self, bound: float) -> int:
        return sum(1 for _, value in self._entries if value <= bound)


class _CountWindow:
    """Sliding window of bare arrival timestamps (arrivals/heartbeats/actions)."""

    def __init__(self, window_seconds: float) -> None:
        self._window_seconds = window_seconds
        self._entries: deque[float] = deque()

    def add(self, at: float) -> None:
        self._entries.append(at)

    def prune(self, now: float) -> None:
        cutoff = now - self._window_seconds
        while self._entries and self._entries[0] < cutoff:
            self._entries.popleft()

    def count(self) -> int:
        return len(self._entries)


class WindowStore:
    """Per-(interface, instance, direction) sliding-window store.

    Reads (``timeliness``, ``reliability_*``, ``availability_*``, ``odte_*``)
    operate on whatever is currently in the deques — call :meth:`prune_all`
    with the current time before reading if stale entries must not count
    (the collector always does this before recomputing gauges or building an
    ``/odte`` snapshot).
    """

    def __init__(self, window_seconds: float) -> None:
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")
        self.window_seconds = window_seconds
        self._observations: dict[SeriesKey, _ObservationWindow] = {}
        self._action_requested: dict[tuple[str, str], _CountWindow] = {}
        self._action_completed: dict[tuple[str, str], _CountWindow] = {}
        self._heartbeats: dict[tuple[str, str], _CountWindow] = {}

    # -- recording ---------------------------------------------------- #

    def record_observation(self, key: SeriesKey, *, at: float, value: float) -> None:
        window = self._observations.get(key)
        if window is None:
            window = _ObservationWindow(self.window_seconds)
            self._observations[key] = window
        window.add(at, value)

    def record_action_requested(self, interface: str, instance: str, *, at: float) -> None:
        self._window_for(self._action_requested, interface, instance).add(at)

    def record_action_completed(self, interface: str, instance: str, *, at: float) -> None:
        self._window_for(self._action_completed, interface, instance).add(at)

    def record_heartbeat(self, interface: str, instance: str, *, at: float) -> None:
        self._window_for(self._heartbeats, interface, instance).add(at)

    def _window_for(
        self, table: dict[tuple[str, str], _CountWindow], interface: str, instance: str
    ) -> _CountWindow:
        key = (interface, instance)
        window = table.get(key)
        if window is None:
            window = _CountWindow(self.window_seconds)
            table[key] = window
        return window

    # -- pruning -------------------------------------------------------- #

    def prune_all(self, now: float) -> None:
        for window in self._observations.values():
            window.prune(now)
        for table in (self._action_requested, self._action_completed, self._heartbeats):
            for window in table.values():
                window.prune(now)

    # -- raw counts ------------------------------------------------------ #

    def observation_count(self, key: SeriesKey) -> int:
        window = self._observations.get(key)
        return window.count() if window else 0

    def observation_count_at_most(self, key: SeriesKey, bound: float) -> int:
        window = self._observations.get(key)
        return window.count_at_most(bound) if window else 0

    def action_requested_count(self, interface: str, instance: str) -> int:
        window = self._action_requested.get((interface, instance))
        return window.count() if window else 0

    def action_completed_count(self, interface: str, instance: str) -> int:
        window = self._action_completed.get((interface, instance))
        return window.count() if window else 0

    def heartbeat_count(self, interface: str, instance: str) -> int:
        window = self._heartbeats.get((interface, instance))
        return window.count() if window else 0

    # -- discovery (what series/instances currently exist) --------------- #

    def known_pt_to_dt_instances(self, interface: str) -> set[str]:
        return {
            key.twin_instance
            for key in self._observations
            if key.twin_interface == interface and key.direction == PT_TO_DT
        }

    def known_dt_to_pt_instances(self, interface: str) -> set[str]:
        instances = {
            key.twin_instance
            for key in self._observations
            if key.twin_interface == interface and key.direction == DT_TO_PT
        }
        instances |= {inst for (iface, inst) in self._action_requested if iface == interface}
        instances |= {inst for (iface, inst) in self._action_completed if iface == interface}
        instances |= {inst for (iface, inst) in self._heartbeats if iface == interface}
        return instances

    def all_instances(self, interface: str) -> set[str]:
        """Every instance of ``interface`` this store holds a series for, in either direction."""
        return self.known_pt_to_dt_instances(interface) | self.known_dt_to_pt_instances(interface)

    def instance_count(self, interface: str) -> int:
        """How many distinct instances of ``interface`` are tracked.

        Used by the collector to enforce a per-interface instance cap: series
        keys come from event data on an unauthenticated sink, and are retained
        for the process's lifetime once created (ADR-0014).
        """
        return len(self.all_instances(interface))

    def tracks_instance(self, interface: str, instance: str) -> bool:
        """True if a series already exists for this instance (so it is not new)."""
        return instance in self.all_instances(interface)

    def known_interfaces(self) -> set[str]:
        interfaces = {key.twin_interface for key in self._observations}
        interfaces |= {iface for (iface, _inst) in self._action_requested}
        interfaces |= {iface for (iface, _inst) in self._action_completed}
        interfaces |= {iface for (iface, _inst) in self._heartbeats}
        return interfaces

    # -- Eq. (4)/(8) Timeliness ------------------------------------------ #

    def timeliness(self, key: SeriesKey, desired_td: float) -> float | None:
        """Eq. (4)/(8): fraction of observations o_i <= T_d. ``None`` if empty."""
        n = self.observation_count(key)
        if n == 0:
            return None
        return self.observation_count_at_most(key, desired_td) / n

    # -- Eq. (5) Reliability, PT->DT -------------------------------------- #

    def reliability_pt_to_dt(self, interface: str, instance: str, expected_update_rate_hz: float) -> float:
        """Eq. (5): ``R = u_measured / u_expected``, capped at 1.0.

        Always defined (never ``None``): zero arrivals is a real, meaningful
        R=0.0, not "no data".
        """
        if expected_update_rate_hz <= 0:
            raise ValueError("expected_update_rate_hz must be > 0")
        key = SeriesKey(interface, instance, PT_TO_DT)
        measured_rate = self.observation_count(key) / self.window_seconds
        return min(1.0, measured_rate / expected_update_rate_hz)

    def odte_pt_to_dt(
        self, interface: str, instance: str, desired_td: float, expected_update_rate_hz: float
    ) -> ODTEResult:
        """Eq. (6): ``ODTE_PT->DT = T * R * A`` with A = 1 by definition."""
        key = SeriesKey(interface, instance, PT_TO_DT)
        t = self.timeliness(key, desired_td)
        r = self.reliability_pt_to_dt(interface, instance, expected_update_rate_hz)
        a = 1.0  # Eq. (6): A = 1 by definition for PT->DT (published, not a simplification).
        # An instance this store has seen whose window is now empty has R = 0,
        # so ODTE = T * R * A = 0 whatever T would be (T itself is undefined
        # and its gauge is cleared). Until 04/10/2026 ODTE was cleared too, so
        # an instance that stopped arriving disappeared from every ODTE view
        # instead of scoring 0; with completion events (ADR-0029) that is a
        # stuck twin, exactly what ODTE must show. A silent device (dropout)
        # now scores 0 for the same reason, as the source intends (ADR-0008).
        odte = (t * r * a) if t is not None else 0.0
        return ODTEResult(
            timeliness=t, reliability=r, availability=a, odte=odte, observation_count=self.observation_count(key)
        )

    # -- Eqs. (9)/(10) Reliability & Availability, DT->PT ------------------ #

    def reliability_dt_to_pt(self, interface: str, instance: str) -> float | None:
        """Eq. (9): ``R = a_completed / a_requested``, capped at 1.0.

        ``None`` when zero actions were requested in the window (undefined,
        not zero: no actions were expected, so none can be missing).
        """
        requested = self.action_requested_count(interface, instance)
        if requested == 0:
            return None
        completed = self.action_completed_count(interface, instance)
        return min(1.0, completed / requested)

    def availability_dt_to_pt(
        self, interface: str, instance: str, expected_heartbeat_rate_hz: float | None
    ) -> float | None:
        """Eq. (10): ``A = h_measured / h_expected``, capped at 1.0.

        ``None`` only when no expected heartbeat rate is configured (config
        error under normal operation — CollectorConfig requires this to be
        set whenever DT->PT is enabled).
        """
        if expected_heartbeat_rate_hz is None or expected_heartbeat_rate_hz <= 0:
            return None
        measured_rate = self.heartbeat_count(interface, instance) / self.window_seconds
        return min(1.0, measured_rate / expected_heartbeat_rate_hz)

    def odte_dt_to_pt(
        self,
        interface: str,
        instance: str,
        action_desired_td: float,
        expected_heartbeat_rate_hz: float | None,
    ) -> ODTEResult:
        """Eq. (11): ``ODTE_DT->PT = T * R * A``."""
        key = SeriesKey(interface, instance, DT_TO_PT)
        t = self.timeliness(key, action_desired_td)
        r = self.reliability_dt_to_pt(interface, instance)
        a = self.availability_dt_to_pt(interface, instance, expected_heartbeat_rate_hz)
        odte = (t * r * a) if (t is not None and r is not None and a is not None) else None
        return ODTEResult(
            timeliness=t, reliability=r, availability=a, odte=odte, observation_count=self.observation_count(key)
        )
