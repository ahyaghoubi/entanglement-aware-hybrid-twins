"""Run-record I/O: read experiment run records from JSON or CSV, validate
them against the schema below, and generate synthetic fixtures for tests.

Minimal run-record schema (one record per run)::

    {
      "run_id": "<str>",
      "system": "<str>",           # e.g. "KTWIN-vanilla", "Ours-predictive"
      "scenario": "<str>",         # e.g. "smart-city-1n-burst"
      "seed": <int>,
      "git_sha": "<str>",
      "started_at": "<str>",       # a timestamp string, kept opaque here
      "metrics": {"<name>": <number> | [<number>, ...]},
      "fidelity": {...}            # optional: run-monitor readings
                                    # (docs/evaluation.md, "Fidelity monitors")
    }

A metric value may be a single number (one summary per run, e.g.
throughput) or a list of numbers (a per-run time series or per-request
sample, e.g. per-request latencies within the run); ``report.py`` reduces
list-valued metrics to their per-run median before cross-run comparison.

Standard-library only (``json``, ``csv``, ``pathlib``), per the package
rationale in ``analysis/__init__.py``.
"""

from __future__ import annotations

import csv
import json
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

__all__ = [
    "RunRecord",
    "RunRecordError",
    "generate_synthetic_run_records",
    "load_run_records",
]

_REQUIRED_KEYS = ("run_id", "system", "scenario", "seed", "git_sha", "started_at", "metrics")
_METRIC_PREFIX = "metrics."
_FIDELITY_PREFIX = "fidelity."


class RunRecordError(ValueError):
    """Raised when a run record, or a run-record file, fails schema validation."""


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    system: str
    scenario: str
    seed: int
    git_sha: str
    started_at: str
    metrics: dict[str, Any]
    fidelity: dict[str, Any] = field(default_factory=dict)

    def metric_values(self, name: str) -> list[float] | None:
        """``metrics[name]`` as a list of floats (a scalar becomes a
        single-element list), or ``None`` if this run does not have it."""
        if name not in self.metrics:
            return None
        value = self.metrics[name]
        if isinstance(value, list):
            return [float(v) for v in value]
        return [float(value)]


def _coerce_record(raw: Any, *, source: str) -> RunRecord:
    if not isinstance(raw, Mapping):
        raise RunRecordError(f"{source}: run record must be an object, got {type(raw).__name__}")
    missing = [key for key in _REQUIRED_KEYS if key not in raw]
    if missing:
        raise RunRecordError(f"{source}: run record missing required keys: {missing}")

    for name in ("run_id", "system", "scenario", "git_sha", "started_at"):
        value = raw[name]
        if not isinstance(value, str) or not value:
            raise RunRecordError(f"{source}: {name!r} must be a non-empty string, got {value!r}")

    seed = raw["seed"]
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise RunRecordError(f"{source}: 'seed' must be an integer, got {seed!r}")

    metrics = raw["metrics"]
    if not isinstance(metrics, Mapping) or not metrics:
        raise RunRecordError(f"{source}: 'metrics' must be a non-empty object")
    for metric_name, metric_value in metrics.items():
        if isinstance(metric_value, list):
            if not metric_value or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) for v in metric_value
            ):
                raise RunRecordError(
                    f"{source}: metric {metric_name!r} list must be non-empty and numeric"
                )
        elif not isinstance(metric_value, (int, float)) or isinstance(metric_value, bool):
            raise RunRecordError(
                f"{source}: metric {metric_name!r} must be a number or a list of numbers"
            )

    fidelity = raw.get("fidelity", {})
    if not isinstance(fidelity, Mapping):
        raise RunRecordError(f"{source}: 'fidelity' must be an object if present")

    return RunRecord(
        run_id=raw["run_id"], system=raw["system"], scenario=raw["scenario"], seed=seed,
        git_sha=raw["git_sha"], started_at=raw["started_at"],
        metrics=dict(metrics), fidelity=dict(fidelity),
    )


def _load_file(path: Path) -> list[RunRecord]:
    if path.suffix == ".json":
        try:
            data = json.loads(path.read_text())
        except json.JSONDecodeError as exc:
            raise RunRecordError(f"{path}: invalid JSON ({exc})") from exc
        items = data if isinstance(data, list) else [data]
        return [_coerce_record(item, source=str(path)) for item in items]
    if path.suffix == ".csv":
        with path.open(newline="") as fh:
            reader = csv.DictReader(fh)
            return [_row_to_record(row, source=str(path)) for row in reader]
    raise RunRecordError(f"unsupported run-record file type: {path}")


def _coerce_csv_number(raw_value: str, key: str, source: str) -> float:
    try:
        return float(raw_value)
    except (TypeError, ValueError) as exc:
        raise RunRecordError(f"{source}: metric column {key!r} is not numeric: {raw_value!r}") from exc


def _row_to_record(row: Mapping[str, str], *, source: str) -> RunRecord:
    core: dict[str, Any] = {}
    metrics: dict[str, Any] = {}
    fidelity: dict[str, Any] = {}
    for key, raw_value in row.items():
        if key is None:
            continue
        if key.startswith(_METRIC_PREFIX):
            metrics[key[len(_METRIC_PREFIX):]] = _coerce_csv_number(raw_value, key, source)
        elif key.startswith(_FIDELITY_PREFIX):
            fidelity[key[len(_FIDELITY_PREFIX):]] = raw_value
        elif key == "seed":
            try:
                core[key] = int(raw_value)
            except (TypeError, ValueError) as exc:
                raise RunRecordError(f"{source}: 'seed' is not an integer: {raw_value!r}") from exc
        else:
            core[key] = raw_value
    raw: dict[str, Any] = {**core, "metrics": metrics, "fidelity": fidelity}
    return _coerce_record(raw, source=source)


def load_run_records(path: str | Path) -> list[RunRecord]:
    """Load run records from a JSON file, a CSV file, or a directory of
    ``*.json``/``*.csv`` files.

    Each JSON file may contain a single record object or a list of record
    objects. CSV columns use dotted names for nested fields, e.g.
    ``metrics.throughput``, ``fidelity.dropped_iterations``.
    """
    p = Path(path)
    if not p.exists():
        raise RunRecordError(f"path does not exist: {p}")
    if p.is_dir():
        files = sorted(p.glob("*.json")) + sorted(p.glob("*.csv"))
        if not files:
            raise RunRecordError(f"no *.json or *.csv run-record files found under {p}")
        records: list[RunRecord] = []
        for f in files:
            records.extend(_load_file(f))
        return records
    return _load_file(p)


def generate_synthetic_run_records(
    *,
    systems: tuple[str, ...] = ("SystemA", "SystemB"),
    scenarios: tuple[str, ...] = ("synthetic-scenario",),
    metric_specs: Mapping[str, tuple[float, float]] | None = None,
    n_per_cell: int | Mapping[str, int] = 12,
    seed: int = 0,
) -> list[RunRecord]:
    """Deterministic SYNTHETIC run records, for tests only.

    Values are drawn from a seeded ``random.Random`` -- they are not, and
    must never be presented as, measurements of any real system. Every
    ``run_id`` is prefixed ``"synthetic-"`` and ``git_sha`` is the fixed
    placeholder ``"0000000synthetic"`` so these records cannot be mistaken
    for real evaluation data downstream.

    ``metric_specs`` maps a metric name to a ``(mean, spread)`` pair; each
    system gets a small deterministic offset from the mean (so systems are
    not identical, exercising real comparisons) plus Gaussian noise of the
    given spread. Default: a single ``"throughput"`` metric.

    ``n_per_cell`` is the run count per (system, scenario) cell; pass a
    mapping keyed by system name to give systems different counts, e.g. to
    exercise an "insufficient data" comparison cell in tests.
    """
    if metric_specs is None:
        metric_specs = {"throughput": (100.0, 15.0)}
    rng = random.Random(seed)
    records: list[RunRecord] = []
    counter = 0
    for scenario in scenarios:
        for system_index, system in enumerate(systems):
            n = n_per_cell.get(system, 12) if isinstance(n_per_cell, Mapping) else n_per_cell
            for run_index in range(n):
                metrics: dict[str, Any] = {}
                for metric_name, (mean, spread) in metric_specs.items():
                    offset = system_index * spread * 0.5
                    value = mean + offset + rng.gauss(0.0, spread)
                    metrics[metric_name] = round(value, 4)
                counter += 1
                records.append(
                    RunRecord(
                        run_id=f"synthetic-{scenario}-{system}-{run_index:03d}",
                        system=system,
                        scenario=scenario,
                        seed=seed * 1000 + counter,
                        git_sha="0000000synthetic",
                        started_at="2026-01-01T00:00:00Z",
                        metrics=metrics,
                        fidelity={"dropped_iterations": 0, "synthetic": True},
                    )
                )
    return records
