"""H3's ``manual_tuning_actions``: the counting rule, and the correction for
records counted by the rule it replaced (ADR-0028).

The metric counts the Twin Interfaces whose overlay patch sets a replica
bound a human chose. Since 24/09/2026 every arm's patch also carries an
``autoScaling`` block that first resets the bounds to the upstream default,
so a merge patch from one arm cannot leak into the next
(``src/manifests/overlays/systems.py``). The original counter counted every
block, reset or not, and so scored every arm 6 in the seed-29092026
campaign, where docs/pre-registration.md registered 0 for ``ours-rule`` and
``ktwin-vanilla`` and 6 for each fixed-replica arm.

A run record is never edited. :func:`correct_records` returns corrected
copies and says what it changed, so the verdict can print the correction
next to the result it affects.

The rule lives here rather than in ``harness.live`` because the analysis runs
without ``src/`` on its path; ``harness.live`` imports it from here, the way
``harness.fidelity`` imports ``analysis.changepoint``. Standard library only
(ADR-0013).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Callable, Sequence

from .io import RunRecord

__all__ = [
    "ADR",
    "LEGACY_DETAIL",
    "METRIC",
    "UPSTREAM_AUTOSCALING",
    "TuningCorrection",
    "correct_records",
    "count_hand_chosen_bounds",
]

METRIC = "manual_tuning_actions"
ADR = "docs/decisions/ADR-0028-manual-tuning-actions-counter.md"

# The bounds every arm's overlay resets to: the upstream Smart City sample has
# no minScale and maxScale 20 on all six Twin Interfaces. Values are compared
# as the YAML text the overlay generator writes.
UPSTREAM_AUTOSCALING: dict[str, str] = {"minScale": "null", "maxScale": "20"}

# How the replaced counter worded its provenance, e.g. "6 interface(s) in
# src/manifests/overlays/ours-rule/twin-interfaces.yaml carry an explicit
# service.autoScaling block, ...".
LEGACY_DETAIL = "carry an explicit service.autoScaling block"
_LEGACY_PATTERN = re.compile(r"^(\d+) interface\(s\) in (\S+) " + re.escape(LEGACY_DETAIL))


def _autoscaling_blocks(text: str) -> list[dict[str, str]]:
    """Each ``autoScaling:`` block's scalar fields, in file order."""
    blocks: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    indent = 0
    for line in text.splitlines():
        stripped = line.strip()
        depth = len(line) - len(line.lstrip())
        if stripped == "autoScaling:":
            current, indent = {}, depth
            blocks.append(current)
        elif current is not None and stripped and depth > indent:
            key, _, value = stripped.partition(":")
            current[key.strip()] = value.strip() or "null"
        elif stripped:
            current = None
    return blocks


def count_hand_chosen_bounds(text: str) -> int:
    """Interfaces whose ``autoScaling`` block sets a bound other than the
    upstream default: one replica decision a human made, not the controller."""
    return sum(
        1 for block in _autoscaling_blocks(text)
        if any(block.get(key, default) != default for key, default in UPSTREAM_AUTOSCALING.items())
    )


def _legacy_count(text: str) -> int:
    """The replaced rule: every ``autoScaling:`` line."""
    return sum(1 for line in text.splitlines() if line.strip() == "autoScaling:")


@dataclass(frozen=True)
class TuningCorrection:
    """What :func:`correct_records` did to one arm's records."""

    system: str
    overlay_path: str
    runs: int
    recorded: float
    corrected: float | None
    problem: str | None = None  # set when the record could not be corrected


def correct_records(
    records: Sequence[RunRecord], read_text: Callable[[str], str | None],
) -> tuple[list[RunRecord], list[TuningCorrection]]:
    """Recount ``manual_tuning_actions`` for every record the replaced rule
    counted, from the overlay file its own provenance names.

    A record is corrected only if the file still gives the legacy rule's
    count that the record holds, i.e. it is plausibly the same file the run
    read. Otherwise the record keeps its value and the problem is reported:
    an uncorrectable value is shown as such, never silently recomputed from
    a different file.
    """
    out: list[RunRecord] = []
    tally: dict[tuple[str, str, float, float | None, str | None], int] = {}
    for record in records:
        scalars = record.fidelity.get("collection", {}).get("scalars", {})
        detail = (scalars.get(METRIC) or {}).get("detail") or ""
        match = _LEGACY_PATTERN.match(detail)
        if match is None or METRIC not in record.metrics:
            out.append(record)
            continue
        recorded = float(record.metrics[METRIC])
        path = match.group(2)
        text = read_text(path)
        corrected: float | None = None
        problem: str | None = None
        if text is None:
            problem = f"{path} not readable"
        elif _legacy_count(text) != recorded:
            problem = f"{path} now has {_legacy_count(text)} autoScaling blocks, not the recorded {recorded:g}"
        else:
            corrected = float(count_hand_chosen_bounds(text))
        key = (record.system, path, recorded, corrected, problem)
        tally[key] = tally.get(key, 0) + 1
        if corrected is None:
            out.append(record)
            continue
        fidelity = dict(record.fidelity)
        fidelity["corrections"] = [*record.fidelity.get("corrections", []), {
            "metric": METRIC, "recorded": recorded, "corrected": corrected, "reference": ADR,
        }]
        out.append(replace(record, metrics={**record.metrics, METRIC: corrected}, fidelity=fidelity))
    corrections = [
        TuningCorrection(system, path, runs, recorded, corrected, problem)
        for (system, path, recorded, corrected, problem), runs in sorted(tally.items(), key=lambda kv: kv[0][:2])
    ]
    return out, corrections
