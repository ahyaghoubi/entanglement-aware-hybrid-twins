"""The Prometheus surface: histogram, gauges and counters.

``ktwin_observation_seconds`` is the histogram ADR-0005 §3 depends on: its
bucket list always includes every configured interface's T_d (and, when
DT->PT is enabled, its action T_d) as an *exact* boundary — enforced by
``config.CollectorConfig`` validation, not by this module — so
``T(T_d, t, O) = increase(ktwin_observation_seconds_bucket{le="T_d"}[t]) /
increase(ktwin_observation_seconds_count[t])`` computes Eq. (4)/(8) exactly
in PromQL with no recording rules.

``ktwin_timeliness``/``ktwin_reliability``/``ktwin_availability``/``ktwin_odte``
are computed in-process (windows.py) so a Grafana panel works without
recording rules too; they carry the same label set as the histogram
(``twin_interface``, ``twin_instance``, ``direction``) and are *never*
aggregated across the ``direction`` label by this collector (ADR-0005 Eq. 12
forbids collapsing the PT->DT/DT->PT pair into one number).

Interface-/system-level aggregates (aggregate.py) are exposed via the
``/odte`` JSON debug endpoint, not as additional Prometheus series: a real
deployment computes them from the per-instance ``ktwin_odte`` series with
PromQL ``avg()``/``min()``, which is exactly what aggregate.py's two views
mirror (see aggregate.py's module docstring).
"""

from __future__ import annotations

from typing import Sequence

from ktwin_common.promtext import Registry

__all__ = ["LABELS", "Metrics"]

LABELS: tuple[str, ...] = ("twin_interface", "twin_instance", "direction")


class Metrics:
    """Owns every metric this collector exposes, backed by one ``Registry``."""

    def __init__(self, registry: Registry, buckets: Sequence[float]) -> None:
        self.registry = registry
        self.content_type = registry.CONTENT_TYPE

        self.observation_seconds = registry.histogram(
            "ktwin_observation_seconds",
            "Per-update/action observation o (ADR-0005 Eq. 2 for direction=pt_to_dt, "
            "Eq. 7 for direction=dt_to_pt); bucket bounds include every configured "
            "interface's T_d exactly (ADR-0005 §3).",
            LABELS,
            buckets=buckets,
        )
        self.timeliness = registry.gauge(
            "ktwin_timeliness",
            "T(T_d, t, O): fraction of in-window observations <= T_d (ADR-0005 Eq. 4/8), "
            "computed in-process over the current window.",
            LABELS,
        )
        self.reliability = registry.gauge(
            "ktwin_reliability",
            "R(t, O): received/completed vs expected, capped at 1.0 (ADR-0005 Eq. 5/9).",
            LABELS,
        )
        self.availability = registry.gauge(
            "ktwin_availability",
            "A: = 1 by definition for direction=pt_to_dt (ADR-0005 Eq. 6); heartbeat-based "
            "for direction=dt_to_pt (Eq. 10).",
            LABELS,
        )
        self.odte = registry.gauge(
            "ktwin_odte",
            "ODTE = T * R * A for this direction only (ADR-0005 Eq. 6/11). Never aggregated "
            "across the direction label — Eq. (12) reports ODTE as a per-direction pair.",
            LABELS,
        )

        self.events_received = registry.counter(
            "ktwin_collector_events_received_total",
            "HTTP POSTs received at the CloudEvent sink, before parsing.",
        )
        self.events_accepted = registry.counter(
            "ktwin_collector_events_accepted_total",
            "CloudEvents accepted and recorded into a direction's observation window.",
            ("direction",),
        )
        self.events_malformed = registry.counter(
            "ktwin_collector_events_malformed_total",
            "CloudEvents rejected as malformed (HTTP 400): not a well-formed CloudEvent, or "
            "missing a required attribute (time / subject / the twin-interface extension).",
        )
        # Deliberately unlabelled. Both counters exist to make an unbounded
        # input visible, so labelling them by the offending interface or
        # instance would recreate the very cardinality problem they guard
        # against (an unauthenticated sink, per ADR-0014).
        self.events_unknown_interface = registry.counter(
            "ktwin_collector_events_unknown_interface_total",
            "CloudEvents rejected because their twin-interface extension names an "
            "interface absent from the collector's configuration. Without a configured "
            "desired timeliness T_d and expected update rate, T and R are not computable "
            "(ADR-0005), so such an event cannot contribute to ODTE and is not stored.",
        )
        self.events_instance_cap = registry.counter(
            "ktwin_collector_events_instance_cap_total",
            "CloudEvents rejected because the interface already tracks its configured "
            "maximum number of distinct twin instances. A non-zero value means either a "
            "misconfigured cap or instance identifiers being generated per event.",
        )
        self.negative_observations = registry.counter(
            "ktwin_collector_negative_observations_total",
            "Observations whose raw (pre-clamp) value was negative — clock skew or a "
            "producer clock ahead of the collector's; a validity signal, not expected "
            "under a well-synchronised deployment.",
            LABELS,
        )

        self.processing_seconds_total = registry.counter(
            "ktwin_collector_processing_seconds_total",
            "Cumulative wall-clock seconds spent handling sink requests (collector "
            "self-overhead; evaluation.md requires this reported separately from the "
            "system under measurement).",
        )
        self.events_since_scrape = registry.gauge(
            "ktwin_collector_events_processed_since_scrape",
            "Sink requests processed since the previous /metrics scrape (collector "
            "self-overhead).",
        )

        self._since_scrape = 0

    @staticmethod
    def labels(twin_interface: str, twin_instance: str, direction: str) -> dict[str, str]:
        return {"twin_interface": twin_interface, "twin_instance": twin_instance, "direction": direction}

    def mark_event_processed(self) -> None:
        self._since_scrape += 1
        self.events_since_scrape.set(float(self._since_scrape))

    def set_or_clear(self, gauge: object, value: float | None, labels: dict[str, str]) -> None:
        """Set a gauge, or clear its series entirely when ``value`` is ``None``.

        Clearing (rather than leaving the last value in place) matters for
        correctness: once a window empties out (pruning, or the interface
        simply going quiet), a stale last-known T/ODTE must not keep
        reporting as if it were current.
        """
        if value is None:
            gauge.clear(labels)  # type: ignore[attr-defined]
        else:
            gauge.set(value, labels)  # type: ignore[attr-defined]

    def render_for_scrape(self) -> str:
        """Render the exposition text and reset the since-scrape overhead gauge."""
        text = self.registry.render()
        self._since_scrape = 0
        self.events_since_scrape.set(0.0)
        return text
