"""Scheduled power cuts: never start a run that cannot finish before one.

The measurement machine has no UPS, and its area's power cuts are scheduled
and announced (bring-up-log.md, 26/09/2026). A run cut off mid-way leaves no
record: resume re-runs it, but its time is lost, and the cluster's databases
take an abrupt power loss mid-write. So before each run the campaign driver
asks this module whether the run can finish, with a margin, before the next
announced cut. If it cannot, the driver waits, with the cluster idle, until
the cut has passed; the power normally drops during that wait, and the
recovery service (experiments/campaign/) resumes after boot.

The schedule is a plain file, re-read before every run so it can be updated
while a campaign is going::

    # announced cuts, in the zone named here (not the machine's own clock)
    TIMEZONE Asia/Tehran
    27/09/2026 14:00-16:00
    28/09/2026 23:30-01:30      # an end before the start means the next day

Dates are DD/MM/YYYY. A line that does not parse is an error, not skipped: a
cut silently dropped from the schedule is exactly the failure this module
exists to prevent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Sequence
from zoneinfo import ZoneInfo

__all__ = ["Outage", "load_schedule", "parse_schedule", "estimate_run_seconds", "wait_for_safe_window"]

_LINE = re.compile(r"^(\d{2})/(\d{2})/(\d{4})\s+(\d{2}):(\d{2})\s*-\s*(\d{2}):(\d{2})$")


@dataclass(frozen=True)
class Outage:
    start: datetime  # timezone-aware
    end: datetime

    def describe(self) -> str:
        return f"{self.start:%d/%m/%Y %H:%M}-{self.end:%H:%M} {self.start.tzname()}"


def parse_schedule(text: str) -> list[Outage]:
    zone: ZoneInfo | None = None
    outages: list[Outage] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("TIMEZONE"):
            zone = ZoneInfo(line.split(None, 1)[1].strip())
            continue
        match = _LINE.match(line)
        if match is None:
            raise ValueError(f"outage schedule line {number} is not 'DD/MM/YYYY HH:MM-HH:MM': {raw!r}")
        if zone is None:
            raise ValueError("outage schedule must name its TIMEZONE before the first cut")
        day, month, year, h1, m1, h2, m2 = map(int, match.groups())
        start = datetime(year, month, day, h1, m1, tzinfo=zone)
        end = datetime(year, month, day, h2, m2, tzinfo=zone)
        if end <= start:
            end += timedelta(days=1)
        outages.append(Outage(start, end))
    return sorted(outages, key=lambda o: o.start)


def load_schedule(path: Path | None) -> list[Outage]:
    """No path, or no file: no known cuts. An unparseable file raises."""
    if path is None or not path.exists():
        return []
    return parse_schedule(path.read_text())


def estimate_run_seconds(
    duration_seconds: float, *, has_http: bool, drain_timeout_seconds: float, lead_in_seconds: float = 0.0,
) -> float:
    """A deliberately pessimistic bound on one run's wall-clock time: the
    window, the wrk2 cross-check (as long as the window) where there is an
    HTTP path, the longest the pre-run queue gate may wait, the longest the
    lead-in may run, and 5 minutes for arm application and collection."""
    return duration_seconds * (2 if has_http else 1) + drain_timeout_seconds + lead_in_seconds + 300.0


def wait_for_safe_window(
    schedule_path: Path | None,
    *,
    needed_seconds: float,
    margin_seconds: float = 600.0,
    recovery_seconds: float = 600.0,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    sleep: Callable[[float], None],
    on_pause: Callable[[Outage, datetime], None] = lambda outage, until: None,
) -> dict:
    """Block until a run of ``needed_seconds`` (plus ``margin_seconds``) fits
    before the next announced cut, and return what happened, for the run
    record. Inside a cut, or too close to one, it waits until the cut's end
    plus ``recovery_seconds`` (the power may return late, and the cluster
    needs time), re-reading the schedule every few minutes."""
    paused = 0.0
    waited_for: list[str] = []
    while True:
        current = now()
        blocking = _blocking_outage(
            load_schedule(schedule_path), current, needed_seconds + margin_seconds, recovery_seconds
        )
        if blocking is None:
            return {"paused_seconds": round(paused, 1), "waited_for_outages": waited_for}
        resume_at = blocking.end + timedelta(seconds=recovery_seconds)
        if blocking.describe() not in waited_for:
            waited_for.append(blocking.describe())
            on_pause(blocking, resume_at)
        chunk = min(300.0, max(1.0, (resume_at - current).total_seconds()))
        sleep(chunk)
        paused += chunk


def _blocking_outage(
    outages: Sequence[Outage], current: datetime, needed_seconds: float, recovery_seconds: float
) -> Outage | None:
    """The first cut that overlaps [now, now + needed], where a cut counts as
    lasting until its end plus the recovery margin: power announced back at
    16:00 may return late, and a cluster that just booted is not ready."""
    finish = current + timedelta(seconds=needed_seconds)
    for outage in outages:
        if outage.end + timedelta(seconds=recovery_seconds) <= current:
            continue
        if outage.start <= finish:
            return outage
        break
    return None
