"""Campaign progress notifications over ntfy or Bale (bring-up-log.md, 26/09/2026).

Run every few minutes by a systemd timer, independently of the harness, so it
can also report the harness itself dying. Each tick it looks at the run-record
directory and the harness's systemd unit, and pushes a short message for:

- every new run record: valid, or invalid plus the names of the monitors
  that failed;
- the harness unit leaving ``active``: finished (with valid/invalid counts)
  or failed;
- a stall: the unit is active but no new record has appeared for
  ``stall_minutes``;
- a daily heartbeat, so silence can never be mistaken for "all fine";
- the host rebooting (its boot ID changed), which on this machine almost
  always means a power cut;
- the campaign pausing for an announced power cut, or failing its post-boot
  readiness gate, read from ``<runs>/_campaign/status.json``. That status
  also stops the long, legitimate quiet of an outage pause being reported as
  a stall.

It never sends a measured value. Status only: pushing campaign numbers to a
third-party service would be publishing them, and nothing measured may be
quoted before the campaign is analysed (README.md, integrity rule 1). Run IDs,
monitor names and counts of runs are not measurements.

ntfy.sh became unreachable from the measurement machine on 07/10/2026 while
Bale's bot API stayed reachable (checked 24/10/2026), so a Bale bot is the
second transport: with ``BALE_TOKEN`` set, messages go to that bot's chat
instead of ntfy. The same rule holds there, status only. The bot also answers
a few read-only commands from that one chat (``/status``, ``/progress``,
``/last``, ``/invalid``, ``/help``), long-polling for the rest of each tick;
nothing it answers starts, stops or changes anything.

State lives in one JSON file, so an alert is sent once, not every tick, and a
message that failed to send is kept and retried on the next tick. Standard
library only (ADR-0013).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Callable, Sequence

__all__ = ["Config", "Message", "load_config", "tick", "main"]


@dataclass(frozen=True)
class Config:
    ntfy_server: str
    ntfy_topic: str
    runs_dir: Path
    unit: str
    stall_minutes: float = 60.0
    heartbeat_hour: int = 9
    bale_token: str = ""
    bale_chat_id: str = ""
    matrix: Path | None = None
    poll_seconds: float = 240.0
    preregistration: Path | None = None
    # Times in messages, the heartbeat hour and /progress's finish estimate
    # are in this zone (07/11/2026: the author reads them in Tehran; the
    # machine's own clock is CET).
    timezone_name: str = "Asia/Tehran"
    # Short campaign label leading every message, e.g. "C4".
    label: str = ""


# Iran has kept +03:30 all year since 2022 (no DST), so this is exact if the
# host ever lacks the tz database.
_TEHRAN_FALLBACK = timezone(timedelta(hours=3, minutes=30), "IRST")


def zone(name: str) -> tzinfo:
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:  # missing tzdata or an unknown name
        return _TEHRAN_FALLBACK if name == "Asia/Tehran" else timezone.utc


def zone_label(name: str) -> str:
    return "Tehran" if name == "Asia/Tehran" else name


def stamp(config: "Config", epoch: float) -> str:
    """``DD/MM/YYYY HH:MM Tehran``: when the event happened, in the
    configured zone."""
    moment = datetime.fromtimestamp(epoch, zone(config.timezone_name))
    return f"{moment.strftime('%d/%m/%Y %H:%M')} {zone_label(config.timezone_name)}"


@dataclass(frozen=True)
class Message:
    title: str
    body: str
    priority: str = "default"  # ntfy: min | low | default | high | urgent
    tags: str = ""
    # When the event was observed (epoch seconds). Kept through retries, so a
    # message delivered late still says when it happened.
    at: float | None = None

    def to_json(self) -> dict:
        return {"title": self.title, "body": self.body, "priority": self.priority, "tags": self.tags, "at": self.at}

    @staticmethod
    def from_json(d: dict) -> "Message":
        return Message(d["title"], d["body"], d.get("priority", "default"), d.get("tags", ""), d.get("at"))


BALE_API = "https://tapi.bale.ai"


def load_config(path: Path, *, require_chat: bool = True) -> Config:
    """``KEY=value`` lines. Unknown keys are rejected, so a typo fails loudly.
    ``require_chat=False`` is for ``--bale-chats``, run before the chat ID is
    known."""
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep:
            raise ValueError(f"{path}: not KEY=value: {line!r}")
        values[key.strip()] = value.strip()
    known = {"NTFY_SERVER", "NTFY_TOPIC", "RUNS_DIR", "UNIT", "STALL_MINUTES", "HEARTBEAT_HOUR",
             "BALE_TOKEN", "BALE_CHAT_ID", "MATRIX", "POLL_SECONDS", "PREREGISTRATION",
             "TIMEZONE", "LABEL"}
    unknown = sorted(set(values) - known)
    if unknown:
        raise ValueError(f"{path}: unknown key(s) {unknown}")
    if values.get("BALE_TOKEN"):
        transport = ("BALE_CHAT_ID",) if require_chat else ()
    else:
        transport = ("NTFY_TOPIC",)
    for required in (*transport, "RUNS_DIR", "UNIT"):
        if not values.get(required):
            raise ValueError(f"{path}: {required} is required")
    return Config(
        ntfy_server=values.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/"),
        ntfy_topic=values.get("NTFY_TOPIC", ""),
        runs_dir=Path(values["RUNS_DIR"]),
        unit=values["UNIT"],
        stall_minutes=float(values.get("STALL_MINUTES", "60")),
        heartbeat_hour=int(values.get("HEARTBEAT_HOUR", "9")),
        bale_token=values.get("BALE_TOKEN", ""),
        bale_chat_id=values.get("BALE_CHAT_ID", ""),
        matrix=Path(values["MATRIX"]) if values.get("MATRIX") else None,
        poll_seconds=float(values.get("POLL_SECONDS", "240")),
        preregistration=Path(values["PREREGISTRATION"]) if values.get("PREREGISTRATION") else None,
        timezone_name=values.get("TIMEZONE") or "Asia/Tehran",
        label=values.get("LABEL", ""),
    )


def _record_files(runs_dir: Path) -> list[Path]:
    # Only finished records: the harness writes <run_id>.json atomically
    # (run._atomic_write_json), so a temporary file never matches.
    return sorted(p for p in runs_dir.glob("*.json") if p.is_file())


def _describe_record(path: Path) -> Message:
    try:
        record = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        return Message(f"Unreadable run record: {path.name}", f"{type(exc).__name__}", "high", "warning")
    run_id = record.get("run_id", path.stem)
    fidelity = record.get("fidelity") or {}
    failed = [c.get("name", "?") for c in fidelity.get("checks", []) if not c.get("passed", True)]
    notes = []
    throttle = (record.get("metrics") or {}).get("throttle_event_count")
    if isinstance(throttle, (int, float)) and throttle > 0:
        notes.append("thermal throttling recorded")
    gate = fidelity.get("pre_run_queue_gate") or {}
    if gate.get("purged_ready_messages"):
        notes.append("backlog purged before this run")
    tail = ("\n" + "; ".join(notes)) if notes else ""
    if fidelity.get("valid"):
        return Message(f"Run valid: {run_id}", "All fidelity monitors passed." + tail, "default", "white_check_mark")
    return Message(
        f"Run INVALID: {run_id}",
        "Failed monitors: " + (", ".join(failed) if failed else "(none named)") + tail,
        "high", "x",
    )


def _unit_state(unit: str, run: Callable[[Sequence[str]], str]) -> tuple[str, str]:
    """``(ActiveState, Result)`` of a systemd unit; ``("unknown", "")`` if
    systemctl cannot say (a unit never started reads as ``inactive``)."""
    try:
        out = run(["systemctl", "show", unit, "-p", "ActiveState", "-p", "Result"])
    except (OSError, subprocess.SubprocessError):
        return "unknown", ""
    fields = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    return fields.get("ActiveState", "unknown"), fields.get("Result", "")


def _default_run(argv: Sequence[str]) -> str:
    return subprocess.run(list(argv), capture_output=True, text=True, timeout=30, check=False).stdout


def _default_analysis_check(config: Config, new: Sequence[Path]) -> list[str]:
    """Run ``notify.analysis_check`` on the new records, in the idle
    scheduling class: it shares the load generator's CPUs (ADR-0021) and must
    only ever use time the generator does not want."""
    argv = [
        "chrt", "--idle", "0", "nice", "-n", "19", sys.executable, "-m", "notify.analysis_check",
        "--runs", str(config.runs_dir), "--plan", str(config.preregistration), *(p.name for p in new),
    ]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=900, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return [f"analysis check did not run: {type(exc).__name__}"]
    if done.returncode != 0:
        last = (done.stderr.strip().splitlines() or ["no output"])[-1]
        return [f"analysis check exited {done.returncode}: {re.sub(r'[0-9]+', '#', last)[:160]}"]
    return [line for line in done.stdout.splitlines() if line.strip()]


def _read_boot_id() -> str | None:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return None


def _read_status(runs_dir: Path) -> dict:
    try:
        return json.loads((runs_dir / "_campaign" / "status.json").read_text())
    except (OSError, ValueError):
        return {}


def tick(
    config: Config,
    state: dict,
    *,
    now: float,
    local_now: datetime,
    run: Callable[[Sequence[str]], str] = _default_run,
    read_boot_id: Callable[[], str | None] = _read_boot_id,
    read_status: Callable[[Path], dict] = _read_status,
    analysis_check: Callable[[Config, Sequence[Path]], list[str]] = _default_analysis_check,
) -> list[Message]:
    """One pass: update ``state`` in place and return the messages to send."""
    messages: list[Message] = []
    if state.get("runs_dir") not in (None, str(config.runs_dir)):
        # Pointed at a new campaign directory: forget what was seen in the
        # old one. Run IDs repeat across campaigns (a re-run of the same
        # cells has the same names), so carrying the old set over would
        # silence every notification for the new one.
        for key in ("seen_records", "last_new_record_at", "stall_alerted"):
            state.pop(key, None)
    state["runs_dir"] = str(config.runs_dir)
    seen: set[str] = set(state.get("seen_records", []))
    first_tick = "seen_records" not in state
    files = _record_files(config.runs_dir) if config.runs_dir.exists() else []
    # Seen records are keyed by FULL PATH, not file name: run IDs repeat
    # across campaigns (a re-run of the same cells has the same names). Keyed
    # by name, a state carried over from another directory -- including one
    # written before `runs_dir` was tracked -- silenced every record of the
    # new campaign and raised a false stall alert (26/09/2026).
    new = [p for p in files if str(p) not in seen]
    if new:
        state["last_new_record_at"] = now
        state["stall_alerted"] = False
        state["failure_alerted"] = False
    if first_tick:
        # Starting to watch a directory that already has records: say how many
        # there are once, rather than replaying one message per old record.
        if files:
            messages.append(Message("Watching campaign", f"{len(files)} existing run record(s) in {config.runs_dir.name}."))
    else:
        planned_total = sum(_planned_per_scenario(config.matrix).values())
        already = len(files) - len(new)
        for index, path in enumerate(new, start=1):
            message = _describe_record(path)
            count = already + index
            progress = f"Run {count} of {planned_total}." if planned_total else f"Run record {count}."
            messages.append(replace(message, body=f"{message.body}\n{progress}"))
        if new and config.preregistration is not None:
            problems = analysis_check(config, new)
            if problems:
                messages.append(Message(
                    "Analysis check: PROBLEM",
                    "\n".join(problems[:10]) + (f"\n(+{len(problems) - 10} more)" if len(problems) > 10 else ""),
                    "high", "warning",
                ))
    seen.update(str(p) for p in files)
    state["seen_records"] = sorted(seen)

    boot_id = read_boot_id()
    if boot_id and state.get("boot_id") not in (None, boot_id):
        messages.append(Message(
            "Machine REBOOTED",
            "The host restarted (most likely a power cut). The campaign service resumes on its own "
            "after its readiness gate; watch for it starting again.", "high", "zap",
        ))
    if boot_id:
        state["boot_id"] = boot_id

    status = read_status(config.runs_dir)
    status_state = status.get("state")
    if status_state != state.get("status_state"):
        if status_state == "paused_for_outage":
            messages.append(Message(
                "Paused for a scheduled power cut",
                f"Cut {status.get('outage', '?')}; the next run ({status.get('next_run', '?')}) starts no "
                f"earlier than {status.get('resume_after', '?')}.", "default", "pause_button",
            ))
        elif status_state == "cluster_not_ready" and not state.get("blocked_alerted"):
            # Once per episode: the service retries every ~35 min, and a
            # repeat on every retry would bury everything else.
            state["blocked_alerted"] = True
            messages.append(Message(
                "Campaign BLOCKED: cluster not ready",
                f"The post-boot readiness gate timed out; it retries every 5 min. {status.get('detail', '')}"[:400],
                "urgent", "rotating_light",
            ))
        elif status_state == "harness_failed" and not state.get("failure_alerted"):
            # Once per episode, reset only by a new run record: a failure
            # that repeats on every retry (27/09/2026: a missing Secret,
            # seven hours of identical alerts) says nothing new after the
            # first, and "running" is written before a run can fail again.
            state["failure_alerted"] = True
            messages.append(Message(
                "Harness exited with an error",
                f"Exit code {status.get('exit_code', '?')}; the service retries every 5 min. "
                "See the campaign log. Not repeated until a run record lands.", "high", "warning",
            ))
        if status_state == "running":
            state["blocked_alerted"] = False
        state["status_state"] = status_state

    active, result = _unit_state(config.unit, run)
    previous = state.get("unit_state")
    # "activating" is systemd's auto-restart pending: part of the retry
    # loop, not a start or a stop worth a message of its own.
    if active == "active" and previous != "active":
        state["unit_active_since"] = now
        state["stall_alerted"] = False
        if previous is not None and previous != "activating":
            messages.append(Message(f"Harness started ({config.unit})", "Watching for run records.", "low", "arrow_forward"))
    if previous == "active" and active not in ("active", "activating"):
        valid, invalid = _count_validity(files)
        if result == "success":
            messages.append(Message(
                f"Harness finished ({config.unit})",
                f"{len(files)} run record(s): {valid} valid, {invalid} invalid.", "high", "checkered_flag",
            ))
        else:
            messages.append(Message(
                f"Harness STOPPED ({config.unit})",
                f"Unit is {active} (result: {result or 'unknown'}). {len(files)} run record(s) so far; "
                "a restart resumes from the last complete record.", "urgent", "rotating_light",
            ))
    state["unit_state"] = active

    # A stall is only a stall while a run should be producing a record: not
    # while waiting out a power cut, gating on the cluster, or warming up.
    if active == "active" and status_state in (None, "running"):
        since = max(
            state.get("last_new_record_at", 0.0), state.get("unit_active_since", now),
            float(status.get("since_epoch", 0.0)) if status_state == "running" else 0.0,
        )
        quiet_minutes = (now - since) / 60.0
        if quiet_minutes >= config.stall_minutes and not state.get("stall_alerted"):
            messages.append(Message(
                "Campaign may be STALLED",
                f"Harness is running but no new run record for {quiet_minutes:.0f} min "
                f"(threshold {config.stall_minutes:.0f} min).", "urgent", "hourglass",
            ))
            state["stall_alerted"] = True

    today = local_now.date().isoformat()
    if local_now.hour >= config.heartbeat_hour and state.get("last_heartbeat") != today:
        if not first_tick:
            valid, invalid = _count_validity(files)
            messages.append(Message(
                "Daily heartbeat",
                f"Harness {active}. {len(files)} run record(s): {valid} valid, {invalid} invalid.",
                "low", "heartbeat",
            ))
        state["last_heartbeat"] = today
    return [m if m.at is not None else replace(m, at=now) for m in messages]


def _count_validity(files: Sequence[Path]) -> tuple[int, int]:
    valid = invalid = 0
    for p in files:
        try:
            ok = bool(json.loads(p.read_text()).get("fidelity", {}).get("valid"))
        except (OSError, ValueError):
            ok = False
        valid += ok
        invalid += not ok
    return valid, invalid


def campaign_label(config: Config) -> str:
    """LABEL if set, else ``C<n>`` from a ``campaign<n>`` component of
    RUNS_DIR (``~/work/campaign4/runs`` -> ``C4``), else nothing. Derived so
    a new campaign is labelled without editing the root-owned config."""
    if config.label:
        return config.label
    match = re.search(r"campaign(\d+)", str(config.runs_dir))
    return f"C{match.group(1)}" if match else ""


def _title(config: Config, message: Message) -> str:
    label = campaign_label(config)
    return f"[{label}] {message.title}" if label else message.title


def _body(config: Config, message: Message) -> str:
    when = message.at if message.at is not None else time.time()
    return f"{message.body}\n{stamp(config, when)}"


def send(config: Config, message: Message, *, opener=urllib.request.urlopen) -> None:
    if config.bale_token:
        _send_bale(config, message, opener=opener)
        return
    request = urllib.request.Request(
        f"{config.ntfy_server}/{config.ntfy_topic}",
        data=_body(config, message).encode("utf-8"),
        method="POST",
        headers={
            # ntfy reads these as the notification's title/priority/tags. HTTP
            # headers must be latin-1, so non-ASCII is dropped from the title.
            "Title": _title(config, message).encode("ascii", "ignore").decode(),
            "Priority": message.priority,
            **({"Tags": message.tags} if message.tags else {}),
        },
    )
    with opener(request, timeout=20) as response:
        if response.status >= 300:
            raise OSError(f"ntfy answered HTTP {response.status}")


def _bale_call(config: Config, method: str, payload: dict, *, opener=urllib.request.urlopen) -> dict:
    # A long poll holds the request open for its own timeout, so the socket
    # timeout must outlast it or every quiet poll reads as a failure.
    """One Bot API call. Bale's API is Telegram's shape: a JSON body, and an
    ``ok`` field that can be false on HTTP 200."""
    request = urllib.request.Request(
        f"{BALE_API}/bot{config.bale_token}/{method}",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with opener(request, timeout=20 + int(payload.get("timeout", 0))) as response:
        answer = json.loads(response.read() or b"{}")
    if response.status >= 300 or not answer.get("ok"):
        # Never echo the URL: it carries the token.
        raise OSError(f"bale {method} answered HTTP {response.status}: {answer.get('description', '')}")
    return answer


def _send_bale(config: Config, message: Message, *, opener=urllib.request.urlopen) -> None:
    # No headers to carry title and priority, so they lead the text.
    urgent = "[!] " if message.priority in ("high", "urgent") else ""
    _bale_call(config, "sendMessage",
               {"chat_id": config.bale_chat_id, "text": f"{urgent}{_title(config, message)}\n{_body(config, message)}"},
               opener=opener)


def bale_chats(config: Config, *, opener=urllib.request.urlopen) -> list[tuple[str, str]]:
    """(chat ID, name) for every chat that has messaged the bot recently, to
    find BALE_CHAT_ID once: send the bot any message, then run --bale-chats."""
    chats: dict[str, str] = {}
    for update in _bale_call(config, "getUpdates", {}, opener=opener).get("result", []):
        chat = (update.get("message") or {}).get("chat") or {}
        if "id" in chat:
            chats[str(chat["id"])] = chat.get("title") or chat.get("username") or chat.get("first_name") or ""
    return sorted(chats.items())


HELP = """Read-only commands:
/status - harness state and the run in progress
/progress - runs done of planned, per scenario, rough finish time (Tehran)
/last [n] - the last n runs (default 5), valid or not
/invalid - every invalid run and its failed monitors
/help - this list"""


def _planned_per_scenario(matrix: Path | None) -> dict[str, int]:
    """Runs planned per scenario, from the run matrix's repetition policy
    (fixed n, ADR-0031). Empty if no matrix is configured or readable."""
    if matrix is None:
        return {}
    try:
        raw = json.loads(matrix.read_text())
    except (OSError, ValueError):
        return {}
    policy = raw.get("repetition_policy") or {}
    per_cell, per_scenario = policy.get("minimum_per_cell", 0), policy.get("minimum_per_scenario") or {}
    planned: dict[str, int] = {}
    for cell in raw.get("cells", []):
        scenario = cell.get("scenario", "?")
        planned[scenario] = planned.get(scenario, 0) + int(per_scenario.get(scenario, per_cell))
    return planned


def _validity(path: Path) -> tuple[bool, list[str]]:
    try:
        fidelity = json.loads(path.read_text()).get("fidelity") or {}
    except (OSError, ValueError):
        return False, ["unreadable record"]
    failed = [c.get("name", "?") for c in fidelity.get("checks", []) if not c.get("passed", True)]
    return bool(fidelity.get("valid")), failed


def _ago(seconds: float) -> str:
    minutes = int(max(seconds, 0) // 60)
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


def answer(
    config: Config,
    text: str,
    *,
    now: float,
    run: Callable[[Sequence[str]], str] = _default_run,
    read_status: Callable[[Path], dict] = _read_status,
) -> str | None:
    """The reply to one chat message, or None for anything not a command.
    Status only: run IDs, counts, monitor names and times, never a metric."""
    words = text.strip().split()
    if not words or not words[0].startswith("/"):
        return None
    command = words[0].split("@", 1)[0].lower()
    files = _record_files(config.runs_dir) if config.runs_dir.exists() else []
    files_by_time = sorted(files, key=lambda p: p.stat().st_mtime)
    if command in ("/help", "/start"):
        return HELP
    if command == "/status":
        active, result = _unit_state(config.unit, run)
        status = read_status(config.runs_dir)
        valid = sum(_validity(p)[0] for p in files)
        lines = [f"Now: {stamp(config, now)}",
                 f"Harness {config.unit}: {active}" + (f" (result: {result})" if active != "active" and result else "")]
        if status.get("state"):
            since = float(status.get("since_epoch", now))
            lines.append(f"State: {status['state']} since {stamp(config, since)} ({_ago(now - since)})")
        if status.get("run_id"):
            lines.append(f"Current run: {status['run_id']}")
        lines.append(f"Records: {len(files)} ({valid} valid, {len(files) - valid} invalid)")
        if files_by_time:
            last = files_by_time[-1].stat().st_mtime
            lines.append(f"Last record: {stamp(config, last)} ({_ago(now - last)} ago)")
        return "\n".join(lines)
    if command == "/progress":
        planned = _planned_per_scenario(config.matrix)
        done: dict[str, int] = {}
        for p in files:
            scenario = p.stem.split("__", 1)[0]
            done[scenario] = done.get(scenario, 0) + 1
        total = sum(planned.values())
        lines = [f"Done: {len(files)}" + (f" of {total}" if total else " (no MATRIX configured)")]
        for scenario in sorted(set(planned) | set(done)):
            lines.append(f"{scenario}: {done.get(scenario, 0)}" + (f"/{planned[scenario]}" if scenario in planned else ""))
        if total and len(files) >= 2:
            first = files_by_time[0].stat().st_mtime
            per_run = (files_by_time[-1].stat().st_mtime - first) / (len(files) - 1)
            remaining = max(total - len(files), 0) * per_run
            lines.append(f"Rough finish: {stamp(config, now + remaining)} (average pace so far, no pauses)")
        return "\n".join(lines)
    if command == "/last":
        n = int(words[1]) if len(words) > 1 and words[1].isdigit() else 5
        if not files_by_time:
            return "No run records yet."
        lines = []
        for p in files_by_time[-max(1, min(n, 30)):]:
            ok, failed = _validity(p)
            when = datetime.fromtimestamp(p.stat().st_mtime, zone(config.timezone_name)).strftime("%d/%m %H:%M")
            lines.append(f"{when} {'valid' if ok else 'INVALID'}: {p.stem}"
                         + ("" if ok else f" ({', '.join(failed) or 'none named'})"))
        return "\n".join(lines)
    if command == "/invalid":
        bad = [(p.stem, failed) for p in files_by_time for ok, failed in [_validity(p)] if not ok]
        if not bad:
            return f"No invalid runs ({len(files)} records)."
        return "\n".join([f"{len(bad)} invalid of {len(files)}:"] + [f"{rid}: {', '.join(f) or 'none named'}" for rid, f in bad[-30:]])
    return f"Unknown command {command}.\n\n{HELP}"


def poll_commands(
    config: Config,
    state: dict,
    save: Callable[[dict], None],
    *,
    opener=urllib.request.urlopen,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Answer commands from the configured chat until ``poll_seconds`` have
    passed, long-polling Bale. Messages from any other chat are ignored. The
    offset is saved after each batch, so a message is answered once."""
    deadline = clock() + config.poll_seconds
    while (left := deadline - clock()) > 1:
        started = clock()
        try:
            updates = _bale_call(config, "getUpdates",
                                 {"offset": state.get("bale_offset", 0), "timeout": int(min(25, left))},
                                 opener=opener).get("result", [])
        except (OSError, ValueError) as exc:
            print(f"bale getUpdates failed: {exc}", file=sys.stderr)
            updates = []
        for update in updates:
            state["bale_offset"] = max(state.get("bale_offset", 0), int(update.get("update_id", 0)) + 1)
            message = update.get("message") or {}
            if str((message.get("chat") or {}).get("id")) != config.bale_chat_id:
                continue
            reply = answer(config, message.get("text") or "", now=clock())
            if reply:
                try:
                    _bale_call(config, "sendMessage", {"chat_id": config.bale_chat_id, "text": reply}, opener=opener)
                except OSError as exc:
                    print(f"bale reply failed: {exc}", file=sys.stderr)
        if updates:
            save(state)
        # Never spin: if the server ignored the long-poll timeout or failed
        # fast, wait out the rest of a few seconds.
        sleep(max(0.0, 3.0 - (clock() - started)))


def _write_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(state, indent=2))
    os.replace(tmp, path)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="notify.campaign_notify", description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=Path("/etc/thesis-notify.conf"))
    parser.add_argument("--state", type=Path, default=Path("/var/lib/thesis-notify/state.json"))
    parser.add_argument("--dry-run", action="store_true", help="print messages instead of sending them")
    parser.add_argument("--test", action="store_true", help="send one test message and exit")
    parser.add_argument("--bale-chats", action="store_true",
                        help="list chats that have messaged the Bale bot (to find BALE_CHAT_ID) and exit")
    args = parser.parse_args(argv)
    if args.bale_chats:
        for chat_id, name in bale_chats(load_config(args.config, require_chat=False)):
            print(chat_id, name)
        return 0
    config = load_config(args.config)

    if args.test:
        message = Message("Test notification", "Campaign notifications are working.", "default", "bell", at=time.time())
        if args.dry_run:
            print(json.dumps(message.to_json()))
        else:
            send(config, message)
        return 0

    state = json.loads(args.state.read_text()) if args.state.exists() else {}
    pending = [Message.from_json(m) for m in state.get("pending", [])]
    pending += tick(config, state, now=time.time(), local_now=datetime.now(zone(config.timezone_name)))
    unsent: list[Message] = []
    for message in pending:
        if args.dry_run:
            print(json.dumps(message.to_json()))
            continue
        try:
            send(config, message)
        except OSError as exc:
            print(f"send failed, will retry next tick: {exc}", file=sys.stderr)
            unsent.append(message)
    state["pending"] = [m.to_json() for m in unsent[-50:]]
    _write_state(args.state, state)
    if config.bale_token and not args.dry_run and config.poll_seconds > 0:
        poll_commands(config, state, lambda s: _write_state(args.state, s))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
