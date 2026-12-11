"""The capacity pilot's pure helpers (campaign/pilot.py): step windows and
the knee read from them. Calibration only, never a result."""

from __future__ import annotations

from campaign import pilot


def test_steps_follow_the_staircase() -> None:
    profile = {"type": "staircase", "steps": [{"rate_hz": 7.5, "seconds": 120}, {"rate_hz": 15, "seconds": 120}]}
    assert pilot.step_windows(profile, 1000.0) == [(7.5, 1000.0, 1120.0), (15.0, 1120.0, 1240.0)]


def test_the_knee_is_the_first_step_the_twin_cannot_keep_up_with() -> None:
    steps = [
        {"offered_rate_hz": 7.5, "completion_rate_hz": 7.4, "loaded_queue_ready_end": 0},
        {"offered_rate_hz": 15, "completion_rate_hz": 14.8, "loaded_queue_ready_end": 3},
        {"offered_rate_hz": 30, "completion_rate_hz": 16.0, "loaded_queue_ready_end": 1700},
    ]
    assert pilot.knee(steps) == 30
    backlog_only = [{"offered_rate_hz": 15, "completion_rate_hz": 15.0, "loaded_queue_ready_end": 400}]
    assert pilot.knee(backlog_only) == 15
    assert pilot.knee([{"offered_rate_hz": 90, "completion_rate_hz": 89.0, "loaded_queue_ready_end": 0}]) is None
