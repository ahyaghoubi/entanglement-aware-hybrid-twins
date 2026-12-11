"""Structural check of a running campaign's records against its plan (24/10/2026).

Run by the notifier after each new run record, in a separate process in the
idle scheduling class, so it never takes CPU the load generator could use
(the notifier shares the generator's CPUs, ADR-0021). It answers two
questions and prints one line per problem; no output means no problem:

- does every new valid record carry each metric its plan's criteria need for
  that record's scenario and arm? A missing metric would otherwise surface
  only at analysis time, days later, as "insufficient data";
- does every new valid record meet each per-run manipulation check its plan
  registers (a ``threshold`` criterion whose hypothesis is
  ``manipulation_check``)? Plan v4's controller check is the case: an
  ``ours-rule`` run whose EAC never switched is still *valid*, yet it makes
  every confirmatory criterion that depends on the check untestable, and
  until 03/11/2026 nothing said so before the final analysis;
- does the analysis pipeline still run over every record so far?

Campaign 2's first run was invalid for a reason nothing checked until the
run had happened (bring-up-log.md, 24/10/2026); this is the same kind of
gap, on the analysis side.

It never prints a measured value or a verdict: only criterion IDs, metric
names, run IDs and the record's own reason a metric is missing, with digits
removed. The pipeline runs with few resamples and its outputs are discarded:
it is exercised for crashes, never read for results.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import traceback
from pathlib import Path
from typing import Sequence

# A metric a record does not carry is expected, not a problem, when the
# record's own collection entry says why in one of these ways: reaction time
# censored (the arm never scaled out within the horizon; the analysis ties it
# at the horizon via reaction_censored), or no cold start happened at all.
BENIGN_ABSENCE = ("censored", "nothing cold-started")


def _redact(text: str) -> str:
    return re.sub(r"\d+(\.\d+)?", "#", text)


def missing_metrics(record: dict, plan) -> list[str]:
    """Problems with one record: each criterion naming its scenario and arm
    whose metric the record lacks, without a benign reason."""
    metrics = record.get("metrics") or {}
    collection = ((record.get("fidelity") or {}).get("collection") or {}).get("scalars") or {}
    problems = []
    for criterion in plan.criteria:
        if record.get("scenario") not in criterion.scenarios:
            continue
        if record.get("system") not in (criterion.treatment, criterion.reference):
            continue
        if metrics.get(criterion.metric) is not None:
            continue
        reason = str((collection.get(criterion.metric) or {}).get("detail") or "no collection entry")
        if any(marker in reason for marker in BENIGN_ABSENCE):
            continue
        problems.append(
            f"{record.get('run_id', '?')} lacks {criterion.metric} for {criterion.id}: {_redact(reason)[:160]}"
        )
    return problems


def failed_manipulation_checks(record: dict, plan) -> list[str]:
    """Per-run manipulation checks the record does not meet. Only
    ``threshold`` checks are per run; a missing value is left to
    ``missing_metrics``. Says which check, never the value."""
    metrics = record.get("metrics") or {}
    problems = []
    for criterion in plan.criteria:
        if criterion.hypothesis != "manipulation_check" or criterion.kind != "threshold":
            continue
        if record.get("scenario") not in criterion.scenarios or record.get("system") != criterion.treatment:
            continue
        value = metrics.get(criterion.metric)
        if not isinstance(value, (int, float)):
            continue
        met = value >= criterion.margin if criterion.direction == "higher_is_better" else value <= criterion.margin
        if not met:
            problems.append(
                f"{record.get('run_id', '?')} fails manipulation check {criterion.id}: "
                f"{criterion.metric} outside its registered bound"
            )
    return problems


def check(runs: Path, plan_path: Path, new: Sequence[str]) -> list[str]:
    from analysis.io import load_run_records
    from analysis.preregistration import evaluate_plan, load_plan
    from analysis.report import build_comparison_table

    plan = load_plan(plan_path)
    problems: list[str] = []
    for name in new:
        try:
            record = json.loads((runs / name).read_text())
        except (OSError, ValueError) as exc:
            problems.append(f"{name}: unreadable ({type(exc).__name__})")
            continue
        if (record.get("fidelity") or {}).get("valid"):
            problems.extend(missing_metrics(record, plan))
            problems.extend(failed_manipulation_checks(record, plan))
    try:
        records = load_run_records(runs)
        build_comparison_table(records, resamples=50, seed=0)
        evaluate_plan(records, plan, resamples=50, seed=0)
    except Exception as exc:  # any crash is the finding
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        problems.append(
            f"analysis pipeline crashed: {type(exc).__name__} at {Path(frame.filename).name}:{frame.lineno} "
            f"({_redact(str(exc))[:120]})"
        )
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="notify.analysis_check", description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("new", nargs="*", help="file names of the records new since the last check")
    args = parser.parse_args(argv)
    for line in check(args.runs, args.plan, args.new):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
