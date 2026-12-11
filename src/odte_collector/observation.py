"""Pure observation maths: ADR-0005 Eqs. (2) and (7).

No I/O and no shared state here on purpose: everything the collector does
with clocks and CloudEvents boils down to these two subtractions, so they are
kept trivially unit-testable and independent of HTTP/window/clock concerns.

Eq. (2), PT -> DT: ``o_i = t_i^DT - t_i^PT + t_i^exec`` where ``t_i^PT`` is the
CloudEvent ``time`` attribute (producer timestamp), ``t_i^DT`` is the
collector's receipt time, and ``t_i^exec`` is the time the digital twin took
to change state as a result of the update. The published metric does not say
how ``t_i^exec`` is transmitted; this platform's convention (not part of the
published metric) is a CloudEvent extension attribute carrying milliseconds,
named ``execmillis`` by default and configurable via
``CollectorConfig.exec_extension_name``.

Eq. (7), DT -> PT: ``o_{i,a} = t_{i,a}^PT - t_{i,a}^DT + o_{i,a}^{PT->DT}``,
i.e. the round-trip from when the DT issued an action request to when the DT
finished processing the PT's acknowledgement, where the last leg (the
acknowledgement travelling PT -> DT) is itself an Eq. (2) observation.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "ObservationResult",
    "compute_dt_to_pt_observation",
    "compute_exec_seconds",
    "compute_pt_to_dt_observation",
]


@dataclass(frozen=True)
class ObservationResult:
    """The result of an Eq. (2) or Eq. (7) computation.

    ``value`` is what windows.py/metrics.py must use (clamped to >= 0.0);
    ``raw_value`` is kept for diagnostics/logging; ``negative`` flags a raw
    value below zero, which is a clock-skew / producer-clock-ahead validity
    signal, not a real (negative) delay.
    """

    value: float
    raw_value: float
    negative: bool


def compute_exec_seconds(extension_millis: float | None) -> float:
    """Convert the ``t_exec`` CloudEvent extension (milliseconds) to seconds.

    Absent extension (``None``) means the producer did not report ``t_exec``;
    ADR-0005 does not define a fallback, so the platform default is ``0.0``
    (i.e. the observation degrades to plain network + queueing age).
    """
    if extension_millis is None:
        return 0.0
    return float(extension_millis) / 1000.0


def compute_pt_to_dt_observation(
    *, producer_time: float, receipt_time: float, exec_seconds: float = 0.0
) -> ObservationResult:
    """ADR-0005 Eq. (2): ``o_i = t_i^DT - t_i^PT + t_i^exec``.

    A negative raw value means the receipt-time-plus-exec is *before* the
    producer's own timestamp, i.e. the producer's clock is ahead of the
    collector's (or the two are not synchronised). This cannot be a genuine
    negative delay, so the value used downstream is clamped to ``0.0``; the
    caller is responsible for counting the clamp in
    ``ktwin_collector_negative_observations_total`` (this function does not
    touch metrics — see server.py).
    """
    raw = (receipt_time - producer_time) + exec_seconds
    return ObservationResult(value=max(0.0, raw), raw_value=raw, negative=raw < 0.0)


def compute_dt_to_pt_observation(
    *, dt_request_time: float, pt_ack_time: float, pt_to_dt_observation: float
) -> ObservationResult:
    """ADR-0005 Eq. (7): ``o_{i,a} = t_{i,a}^PT - t_{i,a}^DT + o_{i,a}^{PT->DT}``.

    ``pt_to_dt_observation`` is the Eq. (2) observation for the acknowledgement
    message itself (it travels PT -> DT, so it incurs its own network/exec
    delay) — pass the ``.value`` (already clamped) of a prior
    :func:`compute_pt_to_dt_observation` call for that same acknowledgement.
    Same clamping/negative-flag convention as Eq. (2).
    """
    raw = (pt_ack_time - dt_request_time) + pt_to_dt_observation
    return ObservationResult(value=max(0.0, raw), raw_value=raw, negative=raw < 0.0)
