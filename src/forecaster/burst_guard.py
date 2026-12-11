"""The deviation-from-forecast burst guard (docs/design.md, "The
Entanglement-Aware Controller (EAC)" burst-guard paragraph):

    "whenever observed arrivals leave the forecast's confidence band,
    forecast-driven pre-scaling is suspended in favour of the reactive
    queue-depth floor (the deviation-from-forecast principle of BASE,
    arXiv:2402.12962; AAPA's reported 2-8x resource overspend under
    spike-dominated load is the cautionary tale for trusting a predictor
    through bursts)"

This is intentionally the *only* non-parametric safety net in the forecaster
package: :class:`~forecaster.models.HoltWinters`'s prediction interval is an
explicitly-approximate, normal-residual construction (see its docstring),
which is exactly the kind of interval that can be wrong precisely when it
matters most -- at the start of a burst. The guard does not trust the
interval's calibration; it only asks "is the latest observation outside the
band, repeatedly?".

Stateful and dwell-gated so it cannot chatter: a single breaching or
in-band sample never flips the state on its own unless the configured dwell
is 1. ``trip_dwell`` consecutive breaches are required to trip (armed ->
tripped); ``release_dwell`` consecutive in-band samples are required to
release (tripped -> armed). ``trip_threshold`` is an additional tolerance
beyond the band edge before a sample counts as a "breach" at all.
"""

from __future__ import annotations

from enum import Enum

from .models import Prediction

__all__ = ["BurstGuard", "BurstGuardState"]


class BurstGuardState(str, Enum):
    """``armed`` = forecast-driven pre-scaling is trusted; ``tripped`` =
    suspended in favour of the reactive queue-depth floor."""

    ARMED = "armed"
    TRIPPED = "tripped"


def _distance_outside_band(observed: float, lower: float, upper: float, trip_threshold: float) -> float:
    """How far ``observed`` sits outside ``[lower, upper]`` past the
    ``trip_threshold`` tolerance; 0.0 means "not a breach"."""
    if observed < lower:
        distance = lower - observed
    elif observed > upper:
        distance = observed - upper
    else:
        distance = 0.0
    excess = distance - trip_threshold
    return excess if excess > 0.0 else 0.0


class BurstGuard:
    """A stateful, dwell-gated deviation-from-forecast detector.

    Parameters
    ----------
    trip_threshold:
        Extra tolerance (same units as the forecast, e.g. events/s) beyond
        the nearer band edge before an observation counts as a breach at
        all. ``0.0`` means "any excursion outside the band counts".
    trip_dwell:
        Number of *consecutive* breaching observations required before the
        guard trips (``armed`` -> ``tripped``). Must be >= 1.
    release_dwell:
        Number of *consecutive* in-band observations required before the
        guard releases (``tripped`` -> ``armed``). Must be >= 1.
    """

    def __init__(self, *, trip_threshold: float = 0.0, trip_dwell: int = 1, release_dwell: int = 1) -> None:
        if trip_threshold < 0.0:
            raise ValueError("trip_threshold must be >= 0")
        if trip_dwell < 1:
            raise ValueError("trip_dwell must be >= 1")
        if release_dwell < 1:
            raise ValueError("release_dwell must be >= 1")
        self.trip_threshold = trip_threshold
        self.trip_dwell = trip_dwell
        self.release_dwell = release_dwell

        self._state = BurstGuardState.ARMED
        self._reason = "no observations yet"
        self._consecutive_breaches = 0
        self._consecutive_in_band = 0
        self._last_deviation = 0.0

    @property
    def state(self) -> BurstGuardState:
        return self._state

    @property
    def reason(self) -> str:
        return self._reason

    @property
    def last_deviation(self) -> float:
        """The most recent breach distance past the trip threshold (0.0 when
        the latest observation was in band)."""
        return self._last_deviation

    def observe(self, observed: float, prediction: Prediction) -> BurstGuardState:
        """Feed one new observed arrival rate against its forecast band.

        Returns the guard's state *after* processing this observation.
        """
        deviation = _distance_outside_band(observed, prediction.lower, prediction.upper, self.trip_threshold)
        self._last_deviation = deviation
        breaching = deviation > 0.0

        if breaching:
            self._consecutive_breaches += 1
            self._consecutive_in_band = 0
        else:
            self._consecutive_in_band += 1
            self._consecutive_breaches = 0

        if self._state is BurstGuardState.ARMED:
            self._advance_armed(observed, prediction, breaching)
        else:
            self._advance_tripped(breaching)

        return self._state

    def _advance_armed(self, observed: float, prediction: Prediction, breaching: bool) -> None:
        if breaching and self._consecutive_breaches >= self.trip_dwell:
            self._state = BurstGuardState.TRIPPED
            self._reason = (
                f"observed {observed:g} deviated {self._last_deviation:g} beyond the forecast band "
                f"[{prediction.lower:g}, {prediction.upper:g}] for {self._consecutive_breaches} consecutive "
                f"observation(s) (trip_dwell={self.trip_dwell}); forecast-driven pre-scaling suspended in "
                "favour of the reactive queue-depth floor"
            )
        elif breaching:
            self._reason = f"breach {self._consecutive_breaches}/{self.trip_dwell} toward trip"
        else:
            self._reason = "in band"

    def _advance_tripped(self, breaching: bool) -> None:
        if not breaching and self._consecutive_in_band >= self.release_dwell:
            self._state = BurstGuardState.ARMED
            self._reason = (
                f"observed arrivals back in band for {self._consecutive_in_band} consecutive observation(s) "
                f"(release_dwell={self.release_dwell}); forecast-driven pre-scaling re-armed"
            )
        elif breaching:
            self._reason = "still tripped: latest observation also breaches the band"
        else:
            self._reason = f"still tripped: {self._consecutive_in_band}/{self.release_dwell} in-band observations toward release"

    def reset(self) -> None:
        """Return to the initial armed state (e.g. after an operator override
        or a deliberate model refit with a widened band)."""
        self._state = BurstGuardState.ARMED
        self._reason = "reset"
        self._consecutive_breaches = 0
        self._consecutive_in_band = 0
        self._last_deviation = 0.0
