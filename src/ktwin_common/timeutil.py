"""Time parsing and injectable clocks.

The ODTE observation (ADR-0005, Eq. 2) is a difference of timestamps produced
by different processes, so timestamp handling is correctness-critical: parsing
must be exact, and tests must be able to drive time deterministically.

All epoch values are floats in seconds (UTC).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

__all__ = [
    "Clock",
    "FixedClock",
    "SystemClock",
    "format_rfc3339",
    "parse_duration",
    "parse_rfc3339",
]

_RFC3339_RE = re.compile(
    r"^(?P<y>\d{4})-(?P<mo>\d{2})-(?P<d>\d{2})"
    r"[Tt ](?P<h>\d{2}):(?P<mi>\d{2}):(?P<s>\d{2})"
    r"(?P<frac>\.\d+)?"
    r"(?P<tz>[Zz]|[+-]\d{2}:?\d{2})$"
)

_DURATION_RE = re.compile(r"(?P<value>\d+(?:\.\d+)?)(?P<unit>ns|us|ms|s|m|h|d)")

_UNIT_SECONDS = {
    "ns": 1e-9,
    "us": 1e-6,
    "ms": 1e-3,
    "s": 1.0,
    "m": 60.0,
    "h": 3600.0,
    "d": 86400.0,
}

_DAYS_BEFORE_MONTH = (0, 0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334)


def _is_leap(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def _days_from_civil(year: int, month: int, day: int) -> int:
    """Days since 1970-01-01 (proleptic Gregorian), without calendar module."""
    days = 0
    if year >= 1970:
        for y in range(1970, year):
            days += 366 if _is_leap(y) else 365
    else:
        for y in range(year, 1970):
            days -= 366 if _is_leap(y) else 365
    days += _DAYS_BEFORE_MONTH[month]
    if month > 2 and _is_leap(year):
        days += 1
    return days + (day - 1)


def parse_rfc3339(value: str) -> float:
    """Parse an RFC 3339 timestamp into epoch seconds (UTC).

    Accepts a ``Z`` suffix or a numeric offset, and arbitrary fractional-second
    precision. ``datetime.fromisoformat`` is not used because it rejects ``Z``
    on Python < 3.11, and CloudEvents producers emit ``Z`` routinely.

    >>> parse_rfc3339("1970-01-01T00:00:01Z")
    1.0
    >>> parse_rfc3339("2026-09-02T10:00:00.250Z") - parse_rfc3339("2026-09-02T10:00:00Z")
    0.25
    """
    if not isinstance(value, str):
        raise ValueError(f"timestamp must be a string, got {type(value).__name__}")
    match = _RFC3339_RE.match(value.strip())
    if match is None:
        raise ValueError(f"not an RFC 3339 timestamp: {value!r}")
    year = int(match.group("y"))
    month = int(match.group("mo"))
    day = int(match.group("d"))
    hour = int(match.group("h"))
    minute = int(match.group("mi"))
    second = int(match.group("s"))
    if not 1 <= month <= 12:
        raise ValueError(f"month out of range in {value!r}")
    if not 1 <= day <= 31:
        raise ValueError(f"day out of range in {value!r}")
    if hour > 23 or minute > 59 or second > 60:
        raise ValueError(f"time out of range in {value!r}")

    epoch = _days_from_civil(year, month, day) * 86400
    epoch += hour * 3600 + minute * 60 + second

    frac = match.group("frac")
    fraction = float(frac) if frac else 0.0

    tz = match.group("tz")
    offset = 0
    if tz not in ("Z", "z"):
        sign = 1 if tz[0] == "+" else -1
        tz_digits = tz[1:].replace(":", "")
        offset = sign * (int(tz_digits[:2]) * 3600 + int(tz_digits[2:]) * 60)

    return float(epoch - offset) + fraction


def format_rfc3339(epoch: float, *, millis: bool = True) -> str:
    """Format epoch seconds as an RFC 3339 UTC timestamp with ``Z`` suffix."""
    whole = int(epoch // 1)
    struct = time.gmtime(whole)
    base = time.strftime("%Y-%m-%dT%H:%M:%S", struct)
    if millis:
        frac = epoch - whole
        return f"{base}.{int(round(frac * 1000)):03d}Z"
    return f"{base}Z"


def parse_duration(value: str | int | float) -> float:
    """Parse a Go/Prometheus-style duration into seconds.

    Supports ``ns us ms s m h d`` and concatenation (``1h30m``). Bare numbers
    are interpreted as seconds so configuration can use either form.

    >>> parse_duration("200ms")
    0.2
    >>> parse_duration("5m")
    300.0
    >>> parse_duration("1h30m")
    5400.0
    """
    if isinstance(value, (int, float)):
        return float(value)
    text = value.strip()
    if not text:
        raise ValueError("empty duration")
    try:
        return float(text)
    except ValueError:
        pass
    negative = text.startswith("-")
    if negative or text.startswith("+"):
        text = text[1:]
    total = 0.0
    position = 0
    for match in _DURATION_RE.finditer(text):
        if match.start() != position:
            raise ValueError(f"not a duration: {value!r}")
        total += float(match.group("value")) * _UNIT_SECONDS[match.group("unit")]
        position = match.end()
    if position != len(text):
        raise ValueError(f"not a duration: {value!r}")
    return -total if negative else total


class Clock:
    """Wall-clock source. Inject a :class:`FixedClock` in tests."""

    def now(self) -> float:  # pragma: no cover - trivial base
        raise NotImplementedError


class SystemClock(Clock):
    """The real clock.

    Single-machine testbed note (evaluation.md): every component shares one
    kernel clock, so timestamp differences carry no inter-node offset error.
    """

    def now(self) -> float:
        return time.time()


@dataclass
class FixedClock(Clock):
    """Deterministic clock for tests."""

    current: float = 0.0
    _history: list[float] = field(default_factory=list, repr=False)

    def now(self) -> float:
        self._history.append(self.current)
        return self.current

    def set(self, epoch: float) -> None:
        self.current = float(epoch)

    def advance(self, seconds: float) -> float:
        self.current += float(seconds)
        return self.current
