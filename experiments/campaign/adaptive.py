"""Adaptive repetition rounds after the base campaign (ADR-0027).

Once the base plan is complete, ``campaign.resume`` hands over here when
``ADAPTIVE=1``. Each round:

1. assesses every pre-registered cell (``analysis.repetitions``) against the
   records already in ``OUT``;
2. if any confirmatory cell must continue, writes the round's plan to
   ``_campaign/adaptive-rounds.json`` *before* running it: the selected cells
   per scenario and the repetition count one block further on;
3. runs that block per scenario with ``harness run --only ... --minimum-per-cell``,
   which resumes, so a round cut short by a reboot finishes exactly as
   decided rather than being re-decided on the partial data.

When nothing needs more runs, ``_campaign/ADAPTIVE_COMPLETE`` is written and
the status becomes ``finished``. Standard library only (ADR-0013).
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Callable, Sequence

from analysis import io, repetitions
from harness.run import write_campaign_status

__all__ = ["ROUNDS_FILE", "MAX_ROUNDS", "run_rounds"]

ROUNDS_FILE = "adaptive-rounds.json"
# (40 - 10) / 2 runs per arm per block: no cell can need more rounds than this.
MAX_ROUNDS = 15

RunHarness = Callable[[Sequence[str]], int]


def _load_rounds(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text()) if path.exists() else []


def _save_rounds(path: Path, rounds: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rounds, indent=2) + "\n")
    tmp.replace(path)


def _decide(out: Path, matrix: str, preregistration: str) -> dict[str, dict[str, Any]]:
    policy = repetitions.load_policy(matrix)
    criteria = json.loads(Path(preregistration).read_text())["criteria"]
    assessments = repetitions.assess(io.load_run_records(out), criteria, policy)
    return repetitions.next_round(assessments, criteria, policy)


def run_rounds(
    out: Path,
    *,
    seed: int,
    matrix: str,
    preregistration: str,
    run_harness: RunHarness,
    max_rounds: int = MAX_ROUNDS,
) -> int:
    """Run rounds until no confirmatory cell needs more runs. Returns the
    first non-zero harness exit code, or 0 once ``ADAPTIVE_COMPLETE`` is written."""
    campaign_dir = out / "_campaign"
    rounds_path = campaign_dir / ROUNDS_FILE
    rounds = _load_rounds(rounds_path)
    while True:
        if not rounds or rounds[-1].get("completed_at"):
            if len(rounds) >= max_rounds:
                print(f"adaptive: {max_rounds} rounds reached; stopping", file=sys.stderr, flush=True)
                plan: dict[str, dict[str, Any]] = {}
            else:
                plan = _decide(out, matrix, preregistration)
            if not plan:
                (campaign_dir / "ADAPTIVE_COMPLETE").write_text(time.strftime("%d/%m/%Y %H:%M:%S %Z\n"))
                write_campaign_status(out, "finished", adaptive_rounds=len(rounds))
                return 0
            rounds.append({
                "round": len(rounds) + 1,
                "decided_at": time.strftime("%d/%m/%Y %H:%M:%S %Z"),
                "plan": plan,
            })
            _save_rounds(rounds_path, rounds)
        current = rounds[-1]
        for scenario, step in current["plan"].items():
            write_campaign_status(out, "adaptive_round", round=current["round"], scenario=scenario)
            code = run_harness([
                "--only", ",".join(step["cells"]),
                "--minimum-per-cell", str(step["minimum_per_cell"]),
                "--campaign-id", f"campaign-seed{seed}-adaptive-r{current['round']:02d}-{scenario}",
            ])
            if code != 0:
                write_campaign_status(out, "harness_failed", exit_code=code, round=current["round"])
                return code
        current["completed_at"] = time.strftime("%d/%m/%Y %H:%M:%S %Z")
        _save_rounds(rounds_path, rounds)
