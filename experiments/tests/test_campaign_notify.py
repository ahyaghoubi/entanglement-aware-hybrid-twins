"""Campaign notifications: what gets sent, once, and what never gets sent."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from notify import campaign_notify as cn

MORNING = datetime(2026, 9, 26, 8, 0)  # before the 09:00 heartbeat


def _config(tmp_path: Path, **overrides) -> cn.Config:
    base = dict(ntfy_server="https://ntfy.example", ntfy_topic="t", runs_dir=tmp_path / "runs", unit="rehearsal")
    base.update(overrides)
    return cn.Config(**base)


def _unit(active: str, result: str = "success"):
    return lambda argv: f"ActiveState={active}\nResult={result}\n"


def _record(runs: Path, run_id: str, *, valid: bool, failed=(), throttle=0.0, purged=None, latency=123.4) -> None:
    runs.mkdir(parents=True, exist_ok=True)
    checks = [{"name": n, "passed": False, "detail": "x"} for n in failed] + [{"name": "ok_check", "passed": True}]
    record = {
        "run_id": run_id,
        "metrics": {"throttle_event_count": throttle, "latency_p95": latency},
        "fidelity": {"valid": valid, "checks": checks, "pre_run_queue_gate": {"purged_ready_messages": purged or {}}},
    }
    (runs / f"{run_id}.json").write_text(json.dumps(record))


def test_first_tick_summarises_existing_records_instead_of_replaying_them(tmp_path) -> None:
    config = _config(tmp_path)
    _record(config.runs_dir, "a", valid=True)
    _record(config.runs_dir, "b", valid=False, failed=["x"])
    state: dict = {}
    messages = cn.tick(config, state, now=0.0, local_now=MORNING, run=_unit("active"))
    assert [m.title for m in messages] == ["Watching campaign"]
    assert cn.tick(config, state, now=60.0, local_now=MORNING, run=_unit("active")) == []


def test_each_new_record_is_reported_once_with_failed_monitor_names(tmp_path) -> None:
    config = _config(tmp_path)
    state: dict = {}
    cn.tick(config, state, now=0.0, local_now=MORNING, run=_unit("active"))
    _record(config.runs_dir, "run-1", valid=True)
    _record(config.runs_dir, "run-2", valid=False, failed=["queue_depth_bounds", "dropped_iterations_zero"])
    messages = cn.tick(config, state, now=300.0, local_now=MORNING, run=_unit("active"))
    by_title = {m.title: m for m in messages}
    assert "Run valid: run-1" in by_title
    invalid = by_title["Run INVALID: run-2"]
    assert "queue_depth_bounds" in invalid.body and "dropped_iterations_zero" in invalid.body
    assert invalid.priority == "high"
    assert cn.tick(config, state, now=600.0, local_now=MORNING, run=_unit("active")) == []


def test_no_measured_value_ever_appears_in_a_message(tmp_path) -> None:
    config = _config(tmp_path)
    state: dict = {}
    cn.tick(config, state, now=0.0, local_now=MORNING, run=_unit("active"))
    _record(config.runs_dir, "run-1", valid=True, throttle=3.0, purged={"q": 7900}, latency=987.65)
    [message] = cn.tick(config, state, now=300.0, local_now=MORNING, run=_unit("active"))
    text = message.title + message.body
    for value in ("987", "7900", "3.0"):
        assert value not in text
    assert "thermal throttling recorded" in message.body
    assert "backlog purged" in message.body


def test_unit_finishing_and_failing_are_reported(tmp_path) -> None:
    config = _config(tmp_path)
    _record(config.runs_dir, "run-1", valid=True)
    state: dict = {}
    cn.tick(config, state, now=0.0, local_now=MORNING, run=_unit("active"))
    [done] = cn.tick(config, state, now=300.0, local_now=MORNING, run=_unit("inactive", "success"))
    assert done.title.startswith("Harness finished") and "1 valid, 0 invalid" in done.body

    state2: dict = {}
    cn.tick(config, state2, now=0.0, local_now=MORNING, run=_unit("active"))
    [failed] = cn.tick(config, state2, now=300.0, local_now=MORNING, run=_unit("failed", "exit-code"))
    assert failed.title.startswith("Harness STOPPED") and failed.priority == "urgent"
    assert "exit-code" in failed.body


def test_stall_is_alerted_once_and_rearmed_by_a_new_record(tmp_path) -> None:
    config = _config(tmp_path, stall_minutes=60.0)
    state: dict = {}
    cn.tick(config, state, now=0.0, local_now=MORNING, run=_unit("active"))
    assert cn.tick(config, state, now=59 * 60.0, local_now=MORNING, run=_unit("active")) == []
    [stall] = cn.tick(config, state, now=61 * 60.0, local_now=MORNING, run=_unit("active"))
    assert "STALLED" in stall.title and stall.priority == "urgent"
    assert cn.tick(config, state, now=90 * 60.0, local_now=MORNING, run=_unit("active")) == []
    _record(config.runs_dir, "run-1", valid=True)
    assert [m.title for m in cn.tick(config, state, now=100 * 60.0, local_now=MORNING, run=_unit("active"))] == [
        "Run valid: run-1"
    ]
    [again] = cn.tick(config, state, now=161 * 60.0, local_now=MORNING, run=_unit("active"))
    assert "STALLED" in again.title


def test_no_stall_alert_while_the_harness_is_not_running(tmp_path) -> None:
    config = _config(tmp_path)
    state: dict = {}
    cn.tick(config, state, now=0.0, local_now=MORNING, run=_unit("inactive"))
    assert cn.tick(config, state, now=10 * 3600.0, local_now=MORNING, run=_unit("inactive")) == []


def test_heartbeat_once_a_day_after_the_configured_hour(tmp_path) -> None:
    config = _config(tmp_path, heartbeat_hour=9)
    state: dict = {}
    cn.tick(config, state, now=0.0, local_now=MORNING, run=_unit("inactive"))
    [beat] = cn.tick(config, state, now=10.0, local_now=datetime(2026, 9, 26, 9, 5), run=_unit("inactive"))
    assert beat.title == "Daily heartbeat"
    assert cn.tick(config, state, now=20.0, local_now=datetime(2026, 9, 26, 18, 0), run=_unit("inactive")) == []
    [next_day] = cn.tick(config, state, now=30.0, local_now=datetime(2026, 9, 27, 9, 0), run=_unit("inactive"))
    assert next_day.title == "Daily heartbeat"


def test_config_rejects_unknown_keys_and_requires_a_topic(tmp_path) -> None:
    path = tmp_path / "conf"
    path.write_text("NTFY_TOPIC=x\nRUNS_DIR=/r\nUNIT=u\n")
    config = cn.load_config(path)
    assert config.ntfy_server == "https://ntfy.sh" and config.stall_minutes == 60.0
    path.write_text("NTFY_TOPIC=x\nRUNS_DIR=/r\nUNIT=u\nNTFY_TOPICC=typo\n")
    with pytest.raises(ValueError, match="unknown"):
        cn.load_config(path)
    path.write_text("RUNS_DIR=/r\nUNIT=u\n")
    with pytest.raises(ValueError, match="NTFY_TOPIC"):
        cn.load_config(path)


def test_send_posts_to_the_topic_with_ntfy_headers(tmp_path) -> None:
    sent = {}

    class _Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def opener(request, timeout):
        sent.update(url=request.full_url, body=request.data, headers=dict(request.header_items()))
        return _Response()

    cn.send(_config(tmp_path), cn.Message("Run valid: r1", "ok", "high", "x", at=1794036600.0), opener=opener)
    assert sent["url"] == "https://ntfy.example/t"
    assert sent["body"] == b"ok\n07/11/2026 11:00 Tehran"
    assert sent["headers"]["Title"] == "Run valid: r1" and sent["headers"]["Priority"] == "high"


def test_a_failed_send_is_kept_and_retried(tmp_path, monkeypatch) -> None:
    conf = tmp_path / "conf"
    conf.write_text(f"NTFY_TOPIC=t\nRUNS_DIR={tmp_path / 'runs'}\nUNIT=u\n")
    state_path = tmp_path / "state.json"
    monkeypatch.setattr(cn, "_default_run", lambda argv: "ActiveState=failed\nResult=exit-code\n")
    monkeypatch.setattr(cn, "tick", lambda *a, **k: [cn.Message("Harness STOPPED (u)", "b", "urgent")])

    def refuse(*a, **k):
        raise OSError("network down")

    monkeypatch.setattr(cn, "send", refuse)
    cn.main(["--config", str(conf), "--state", str(state_path)])
    assert json.loads(state_path.read_text())["pending"][0]["title"] == "Harness STOPPED (u)"

    delivered = []
    monkeypatch.setattr(cn, "send", lambda config, message: delivered.append(message.title))
    monkeypatch.setattr(cn, "tick", lambda *a, **k: [])
    cn.main(["--config", str(conf), "--state", str(state_path)])
    assert delivered == ["Harness STOPPED (u)"]
    assert json.loads(state_path.read_text())["pending"] == []


def test_a_new_runs_dir_is_watched_afresh_even_with_repeated_run_ids(tmp_path) -> None:
    old = _config(tmp_path, runs_dir=tmp_path / "runs-4")
    state: dict = {}
    _record(old.runs_dir, "steady__ours__rep001", valid=True)
    cn.tick(old, state, now=0.0, local_now=MORNING, run=_unit("active"))
    new = _config(tmp_path, runs_dir=tmp_path / "runs-5")
    cn.tick(new, state, now=60.0, local_now=MORNING, run=_unit("active"))
    _record(new.runs_dir, "steady__ours__rep001", valid=False, failed=["x"])
    messages = cn.tick(new, state, now=120.0, local_now=MORNING, run=_unit("active"))
    assert [m.title for m in messages] == ["Run INVALID: steady__ours__rep001"]


def _status(state_name, **fields):
    return lambda runs_dir: {"state": state_name, **fields} if state_name else {}


def test_a_changed_boot_id_is_reported_as_a_reboot(tmp_path) -> None:
    config = _config(tmp_path)
    state: dict = {}
    cn.tick(config, state, now=0.0, local_now=MORNING, run=_unit("active"), read_boot_id=lambda: "boot-1")
    assert cn.tick(config, state, now=300.0, local_now=MORNING, run=_unit("active"), read_boot_id=lambda: "boot-1") == []
    messages = cn.tick(config, state, now=600.0, local_now=MORNING, run=_unit("active"), read_boot_id=lambda: "boot-2")
    assert [m.title for m in messages] == ["Machine REBOOTED"]


def test_an_outage_pause_is_announced_once_and_never_reads_as_a_stall(tmp_path) -> None:
    config = _config(tmp_path, stall_minutes=60.0)
    state: dict = {}
    paused = _status("paused_for_outage", outage="27/09/2026 14:00-16:00 +0330", next_run="r5",
                     resume_after="27/09/2026 16:10 +0330")
    cn.tick(config, state, now=0.0, local_now=MORNING, run=_unit("active"), read_status=_status("running", since_epoch=0.0))
    [pause] = cn.tick(config, state, now=300.0, local_now=MORNING, run=_unit("active"), read_status=paused)
    assert pause.title == "Paused for a scheduled power cut" and "16:10" in pause.body
    # Three hours of legitimate quiet: no stall alert, and no repeat.
    assert cn.tick(config, state, now=3 * 3600.0, local_now=MORNING, run=_unit("active"), read_status=paused) == []


def test_stall_timer_restarts_when_a_run_starts_after_a_pause(tmp_path) -> None:
    config = _config(tmp_path, stall_minutes=60.0)
    state: dict = {}
    cn.tick(config, state, now=0.0, local_now=MORNING, run=_unit("active"), read_status=_status("paused_for_outage"))
    running = _status("running", since_epoch=3 * 3600.0, run_id="r5")
    assert cn.tick(config, state, now=3 * 3600.0 + 60, local_now=MORNING, run=_unit("active"), read_status=running) == []
    [stall] = cn.tick(config, state, now=4 * 3600.0 + 120, local_now=MORNING, run=_unit("active"), read_status=running)
    assert "STALLED" in stall.title


def test_a_blocked_readiness_gate_is_urgent(tmp_path) -> None:
    config = _config(tmp_path)
    state: dict = {}
    cn.tick(config, state, now=0.0, local_now=MORNING, run=_unit("active"), read_status=_status("waiting_for_cluster"))
    [blocked] = cn.tick(config, state, now=300.0, local_now=MORNING, run=_unit("activating"),
                        read_status=_status("cluster_not_ready", detail="pod ktwin/x not ready"))
    assert blocked.priority == "urgent" and "not ready" in blocked.body


def test_a_gate_retry_loop_alerts_once_not_every_cycle(tmp_path) -> None:
    config = _config(tmp_path)
    state: dict = {}
    sent = []
    cycle = [("active", _status("waiting_for_cluster")), ("activating", _status("cluster_not_ready", detail="x"))] * 3
    for i, (unit_state, status) in enumerate(cycle):
        sent += cn.tick(config, state, now=300.0 * i, local_now=MORNING, run=_unit(unit_state, "exit-code"),
                        read_status=status)
    assert [m.title for m in sent] == ["Campaign BLOCKED: cluster not ready"]
    # Re-armed once a run actually starts.
    cn.tick(config, state, now=5000.0, local_now=MORNING, run=_unit("active"), read_status=_status("running", since_epoch=5000.0))
    later = cn.tick(config, state, now=5300.0, local_now=MORNING, run=_unit("activating", "exit-code"),
                    read_status=_status("cluster_not_ready"))
    assert [m.title for m in later] == ["Campaign BLOCKED: cluster not ready"]


def test_state_from_before_runs_dir_was_tracked_does_not_silence_a_new_directory(tmp_path) -> None:
    # Regression (26/09/2026): the live state had bare record names from
    # runs-4 and no runs_dir key; the runs-5 re-run's records had the same
    # names, so none was reported and a false stall alert fired after 60 min.
    config = _config(tmp_path, runs_dir=tmp_path / "runs-5", stall_minutes=60.0)
    state = {"seen_records": ["steady__ours__rep001.json"], "unit_state": "active",
             "unit_active_since": 0.0, "last_new_record_at": 0.0}
    _record(config.runs_dir, "steady__ours__rep001", valid=True)
    messages = cn.tick(config, state, now=1800.0, local_now=MORNING, run=_unit("active"))
    assert [m.title for m in messages] == ["Run valid: steady__ours__rep001"]
    assert cn.tick(config, state, now=3000.0, local_now=MORNING, run=_unit("active")) == []


def test_a_repeating_harness_failure_alerts_once_until_a_record_lands(tmp_path) -> None:
    # The overnight smoke loop of 27/09/2026: every retry walked the gate, the
    # warm-up and "running" before failing identically, and each one alerted.
    config = _config(tmp_path)
    state: dict = {}
    sent = []
    cycle = [
        ("active", _status("waiting_for_cluster")),
        ("active", _status("warming_up")),
        ("active", _status("running", since_epoch=0.0)),
        ("activating", _status("harness_failed", exit_code=1)),
    ] * 3
    for i, (unit_state, status) in enumerate(cycle):
        sent += cn.tick(config, state, now=300.0 * i, local_now=MORNING, run=_unit(unit_state, "exit-code"),
                        read_status=status)
    failures = [m for m in sent if m.title == "Harness exited with an error"]
    assert len(failures) == 1
    # A new run record re-arms it: a later failure is news again.
    _record(config.runs_dir, "r1", valid=True)
    cn.tick(config, state, now=5000.0, local_now=MORNING, run=_unit("active"), read_status=_status("running", since_epoch=5000.0))
    later = cn.tick(config, state, now=5300.0, local_now=MORNING, run=_unit("activating", "exit-code"),
                    read_status=_status("harness_failed", exit_code=1))
    assert "Harness exited with an error" in [m.title for m in later]


class _BaleResponse:
    def __init__(self, answer: dict, status: int = 200) -> None:
        self.status, self._body = status, json.dumps(answer).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self) -> bytes:
        return self._body


def test_bale_config_needs_a_chat_but_no_ntfy_topic(tmp_path) -> None:
    path = tmp_path / "conf"
    path.write_text("BALE_TOKEN=123:abc\nBALE_CHAT_ID=42\nRUNS_DIR=/r\nUNIT=u\n")
    config = cn.load_config(path)
    assert config.bale_token == "123:abc" and config.bale_chat_id == "42" and config.ntfy_topic == ""
    path.write_text("BALE_TOKEN=123:abc\nRUNS_DIR=/r\nUNIT=u\n")
    with pytest.raises(ValueError, match="BALE_CHAT_ID"):
        cn.load_config(path)
    assert cn.load_config(path, require_chat=False).bale_chat_id == ""


def test_send_goes_to_bale_when_a_token_is_set(tmp_path) -> None:
    sent = {}

    def opener(request, timeout):
        sent.update(url=request.full_url, body=json.loads(request.data))
        return _BaleResponse({"ok": True})

    config = _config(tmp_path, bale_token="123:abc", bale_chat_id="42")
    cn.send(config, cn.Message("Harness STOPPED (u)", "failed", "urgent", at=1794036600.0), opener=opener)
    assert sent["url"] == "https://tapi.bale.ai/bot123:abc/sendMessage"
    assert sent["body"] == {"chat_id": "42", "text": "[!] Harness STOPPED (u)\nfailed\n07/11/2026 11:00 Tehran"}


def test_a_bale_refusal_is_a_failed_send_and_never_echoes_the_token(tmp_path) -> None:
    config = _config(tmp_path, bale_token="123:secret", bale_chat_id="42")
    with pytest.raises(OSError) as raised:
        cn.send(config, cn.Message("t", "b"), opener=lambda r, timeout: _BaleResponse(
            {"ok": False, "description": "chat not found"}))
    assert "chat not found" in str(raised.value) and "secret" not in str(raised.value)


def test_bale_chats_lists_each_chat_once(tmp_path) -> None:
    updates = {"ok": True, "result": [
        {"message": {"chat": {"id": 42, "first_name": "A"}}},
        {"message": {"chat": {"id": 42, "first_name": "A"}}},
        {"edited_message": {}},
    ]}
    config = _config(tmp_path, bale_token="123:abc")
    assert cn.bale_chats(config, opener=lambda r, timeout: _BaleResponse(updates)) == [("42", "A")]


def _matrix(tmp_path: Path) -> Path:
    path = tmp_path / "matrix.json"
    path.write_text(json.dumps({
        "repetition_policy": {"minimum_per_cell": 10, "minimum_per_scenario": {"burst": 20}},
        "cells": [{"scenario": "burst", "system": "a"}, {"scenario": "burst", "system": "b"},
                  {"scenario": "low", "system": "a"}],
    }))
    return path


def test_commands_report_status_progress_and_invalid_runs_without_metrics(tmp_path) -> None:
    runs = tmp_path / "runs"
    _record(runs, "burst__a__rep001", valid=True, latency=987.6)
    _record(runs, "burst__b__rep001", valid=False, failed=["achieved_rate"], latency=987.6)
    config = _config(tmp_path, matrix=_matrix(tmp_path))
    status = {"state": "running", "since_epoch": 0.0, "run_id": "low__a__rep001"}
    kwargs = dict(now=600.0, run=_unit("active"), read_status=lambda d: status)

    reply = cn.answer(config, "/status", **kwargs)
    assert "active" in reply and "low__a__rep001" in reply and "1 valid, 1 invalid" in reply
    progress = cn.answer(config, "/progress", **kwargs)
    assert "Done: 2 of 50" in progress and "burst: 2/40" in progress and "low: 0/10" in progress
    assert "INVALID: burst__b__rep001 (achieved_rate)" in cn.answer(config, "/last 3", **kwargs)
    assert "1 invalid of 2" in cn.answer(config, "/invalid", **kwargs)
    for command in ("/status", "/progress", "/last", "/invalid"):
        assert "987" not in cn.answer(config, command, **kwargs)
    assert cn.answer(config, "hello", **kwargs) is None
    assert "/status" in cn.answer(config, "/nope", **kwargs)


def test_polling_answers_only_the_configured_chat_once(tmp_path) -> None:
    config = _config(tmp_path, bale_token="1:x", bale_chat_id="42", poll_seconds=40.0)
    batches = [[
        {"update_id": 7, "message": {"chat": {"id": 42}, "text": "/help"}},
        {"update_id": 8, "message": {"chat": {"id": 99}, "text": "/status"}},
    ]]
    calls = []
    clock = iter(float(t) for t in range(0, 100, 4))

    def opener(request, timeout):
        body = json.loads(request.data)
        method = request.full_url.rsplit("/", 1)[1]
        calls.append((method, body))
        if method == "getUpdates":
            return _BaleResponse({"ok": True, "result": batches.pop(0) if batches else []})
        return _BaleResponse({"ok": True})

    saved = []
    state: dict = {}
    cn.poll_commands(config, state, saved.append, opener=opener, clock=lambda: next(clock), sleep=lambda s: None)
    replies = [body for method, body in calls if method == "sendMessage"]
    assert len(replies) == 1 and replies[0]["chat_id"] == "42" and "/progress" in replies[0]["text"]
    assert state["bale_offset"] == 9 and saved
    assert [body["offset"] for method, body in calls if method == "getUpdates"][1] == 9


def test_the_socket_timeout_outlasts_the_long_poll(tmp_path) -> None:
    seen = []

    def opener(request, timeout):
        seen.append(timeout)
        return _BaleResponse({"ok": True, "result": []})

    config = _config(tmp_path, bale_token="1:x", bale_chat_id="42")
    cn._bale_call(config, "getUpdates", {"timeout": 25}, opener=opener)
    assert seen[0] > 25


def test_a_new_record_with_an_analysis_problem_is_alerted(tmp_path) -> None:
    runs = tmp_path / "runs"
    _record(runs, "r1", valid=True)
    config = _config(tmp_path, preregistration=tmp_path / "plan.json")
    checked = []

    def check(cfg, new):
        checked.append([p.name for p in new])
        return ["r2 lacks completion_ratio for H1-x: no collection entry"]

    state: dict = {}
    cn.tick(config, state, now=0.0, local_now=MORNING, run=_unit("active"), analysis_check=check)
    assert checked == []  # the first tick summarises, it does not check old records
    _record(runs, "r2", valid=True)
    messages = cn.tick(config, state, now=10.0, local_now=MORNING, run=_unit("active"), analysis_check=check)
    assert checked == [["r2.json"]]
    alert = next(m for m in messages if m.title == "Analysis check: PROBLEM")
    assert "completion_ratio" in alert.body and alert.priority == "high"


def test_no_analysis_alert_when_the_check_is_clean_or_unconfigured(tmp_path) -> None:
    runs = tmp_path / "runs"
    _record(runs, "r1", valid=True)
    for config, check in (
        (_config(tmp_path, preregistration=tmp_path / "plan.json"), lambda cfg, new: []),
        (_config(tmp_path), lambda cfg, new: pytest.fail("checked without a plan")),
    ):
        state: dict = {}
        cn.tick(config, state, now=0.0, local_now=MORNING, run=_unit("active"), analysis_check=check)
        _record(runs, f"r{len(list(runs.glob('*.json'))) + 1}", valid=True)
        messages = cn.tick(config, state, now=10.0, local_now=MORNING, run=_unit("active"), analysis_check=check)
        assert all(m.title != "Analysis check: PROBLEM" for m in messages)



# --------------------------------------------------------------------------- #
# Tehran time, campaign label, progress (07/11/2026)
# --------------------------------------------------------------------------- #


def test_times_are_shown_in_tehran_with_the_label(tmp_path) -> None:
    sent = {}

    def opener(request, timeout):
        sent.update(body=json.loads(request.data))
        return _BaleResponse({"ok": True})

    config = cn.Config(ntfy_server="", ntfy_topic="", runs_dir=tmp_path, unit="u",
                       bale_token="1:a", bale_chat_id="42", label="C4")
    cn.send(config, cn.Message("Run valid: r1", "All fidelity monitors passed.", at=1794036600.0), opener=opener)
    assert sent["body"]["text"] == "[C4] Run valid: r1\nAll fidelity monitors passed.\n07/11/2026 11:00 Tehran"


def test_tehran_fallback_is_plus_three_thirty() -> None:
    assert cn._TEHRAN_FALLBACK.utcoffset(None).total_seconds() == 3.5 * 3600


def test_a_retried_message_keeps_the_time_of_its_event(tmp_path) -> None:
    message = cn.Message("Harness STOPPED (u)", "b", "urgent", at=1794036600.0)
    again = cn.Message.from_json(json.loads(json.dumps(message.to_json())))
    assert again.at == 1794036600.0


def test_tick_stamps_messages_and_reports_progress_against_the_matrix(tmp_path) -> None:
    matrix = tmp_path / "matrix.json"
    matrix.write_text(json.dumps({"repetition_policy": {"minimum_per_cell": 2},
                                   "cells": [{"scenario": "s"}, {"scenario": "s"}]}))
    runs = tmp_path / "runs"
    runs.mkdir()
    config = cn.Config(ntfy_server="", ntfy_topic="t", runs_dir=runs, unit="u", matrix=matrix)
    state: dict = {}
    cn.tick(config, state, now=0.0, local_now=MORNING, run=_unit("active"))
    (runs / "s__a__rep001.json").write_text(json.dumps({"run_id": "s__a__rep001", "fidelity": {"valid": True}}))
    [message] = cn.tick(config, state, now=300.0, local_now=MORNING, run=_unit("active"))
    assert message.at == 300.0
    assert message.body.endswith("Run 1 of 4.")


def test_load_config_reads_timezone_and_label(tmp_path) -> None:
    path = tmp_path / "c.conf"
    path.write_text("NTFY_TOPIC=t\nRUNS_DIR=/r\nUNIT=u\nLABEL=C4\n")
    config = cn.load_config(path)
    assert (config.timezone_name, config.label) == ("Asia/Tehran", "C4")


def test_label_is_derived_from_the_runs_dir_when_not_set(tmp_path) -> None:
    config = cn.Config(ntfy_server="", ntfy_topic="t", runs_dir=Path("/home/x/work/campaign4/runs"), unit="u")
    assert cn.campaign_label(config) == "C4"
    assert cn.campaign_label(replace(config, label="Pilot")) == "Pilot"
    assert cn.campaign_label(replace(config, runs_dir=tmp_path)) == ""
