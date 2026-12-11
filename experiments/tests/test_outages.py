"""Scheduled power cuts (harness/outages.py): never start a run that cannot
finish before the next announced cut."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from harness import outages

TEHRAN = ZoneInfo("Asia/Tehran")
SCHEDULE = """
# announced cuts
TIMEZONE Asia/Tehran
27/09/2026 14:00-16:00
28/09/2026 23:30-01:30   # crosses midnight
"""


def test_parse_reads_the_named_zone_not_the_machine_clock() -> None:
    first, second = outages.parse_schedule(SCHEDULE)
    assert first.start == datetime(2026, 9, 27, 14, 0, tzinfo=TEHRAN)
    # 14:00 Tehran (UTC+3:30) is 10:30 UTC, whatever zone the host runs in.
    assert first.start.astimezone(timezone.utc).strftime("%H:%M") == "10:30"
    assert second.end == datetime(2026, 9, 29, 1, 30, tzinfo=TEHRAN)


def test_a_malformed_line_or_missing_zone_is_an_error_not_skipped() -> None:
    with pytest.raises(ValueError, match="not 'DD/MM/YYYY"):
        outages.parse_schedule("TIMEZONE Asia/Tehran\n27-09-2026 14:00-16:00\n")
    with pytest.raises(ValueError, match="TIMEZONE"):
        outages.parse_schedule("27/09/2026 14:00-16:00\n")


def test_missing_schedule_file_means_no_known_cuts(tmp_path) -> None:
    assert outages.load_schedule(None) == []
    assert outages.load_schedule(tmp_path / "absent") == []


def _clock(start: datetime):
    t = [start]
    return (lambda: t[0]), (lambda s: t.__setitem__(0, t[0] + timedelta(seconds=s))), t


def test_a_run_that_fits_before_the_cut_starts_at_once(tmp_path) -> None:
    path = tmp_path / "cuts"
    path.write_text(SCHEDULE)
    now, sleep, _ = _clock(datetime(2026, 9, 27, 12, 0, tzinfo=TEHRAN))
    result = outages.wait_for_safe_window(path, needed_seconds=3600, margin_seconds=600, now=now, sleep=sleep)
    assert result == {"paused_seconds": 0.0, "waited_for_outages": []}


def test_a_run_that_would_overlap_the_cut_waits_until_after_it(tmp_path) -> None:
    path = tmp_path / "cuts"
    path.write_text(SCHEDULE)
    now, sleep, t = _clock(datetime(2026, 9, 27, 13, 20, tzinfo=TEHRAN))
    paused = []
    result = outages.wait_for_safe_window(
        path, needed_seconds=2400, margin_seconds=600, recovery_seconds=600,
        now=now, sleep=sleep, on_pause=lambda o, until: paused.append(until),
    )
    # 13:20 + 40 min run + 10 min margin crosses 14:00, so it waits until the
    # cut's end plus the recovery margin: 16:10.
    assert paused == [datetime(2026, 9, 27, 16, 10, tzinfo=TEHRAN)]
    assert t[0] >= datetime(2026, 9, 27, 16, 10, tzinfo=TEHRAN)
    assert result["waited_for_outages"] == ["27/09/2026 14:00-16:00 +0330"]
    assert result["paused_seconds"] >= 2.8 * 3600


def test_starting_inside_a_cut_waits_for_its_end(tmp_path) -> None:
    # The usual case after power returns early, or when the cut never came.
    path = tmp_path / "cuts"
    path.write_text(SCHEDULE)
    now, sleep, t = _clock(datetime(2026, 9, 27, 15, 0, tzinfo=TEHRAN))
    outages.wait_for_safe_window(path, needed_seconds=60, margin_seconds=0, recovery_seconds=600, now=now, sleep=sleep)
    assert t[0] >= datetime(2026, 9, 27, 16, 10, tzinfo=TEHRAN)


def test_the_schedule_is_reread_while_waiting(tmp_path) -> None:
    path = tmp_path / "cuts"
    path.write_text(SCHEDULE)
    start = datetime(2026, 9, 27, 13, 50, tzinfo=TEHRAN)
    t = [start]

    def sleep(seconds):
        t[0] += timedelta(seconds=seconds)
        path.write_text("TIMEZONE Asia/Tehran\n")  # the cut was cancelled

    result = outages.wait_for_safe_window(path, needed_seconds=600, now=lambda: t[0], sleep=sleep)
    assert result["paused_seconds"] <= 300.0


def test_run_estimate_is_pessimistic_for_http_scenarios() -> None:
    assert outages.estimate_run_seconds(900, has_http=True, drain_timeout_seconds=600) == 900 * 2 + 600 + 300
    assert outages.estimate_run_seconds(900, has_http=False, drain_timeout_seconds=600) == 900 + 600 + 300
    # Deviation 4: a settling lead-in may run up to its cap before the window.
    assert outages.estimate_run_seconds(
        900, has_http=False, drain_timeout_seconds=600, lead_in_seconds=900,
    ) == 900 + 600 + 900 + 300
