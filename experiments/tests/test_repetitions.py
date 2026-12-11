"""The adaptive repetition rule applied to a campaign (analysis.repetitions,
campaign.adaptive; ADR-0027). Synthetic records only."""

from __future__ import annotations

import json
from pathlib import Path

from analysis import repetitions
from analysis.io import RunRecord
from campaign import adaptive

POLICY = repetitions.Policy(minimum_per_cell=10, maximum_per_cell=40, targets={"median": 0.10, "p95": 0.20})


def _records(scenario, system, metric, values, *, runs=None, valid=True):
    runs = len(values) if runs is None else runs
    out = []
    for i in range(runs):
        metrics = {metric: values[i]} if i < len(values) else {}
        out.append(RunRecord(
            run_id=f"{scenario}__{system}__rep{i + 1:03d}", system=system, scenario=scenario, seed=i,
            git_sha="0000000synthetic", started_at="2026-10-02T00:00:00Z", metrics=metrics,
            fidelity={"valid": valid},
        ))
    return out


def _criterion(cid, metric, treatment, reference=None, scenarios=("s",), status="confirmatory"):
    return {"id": cid, "metric": metric, "treatment": treatment, "reference": reference,
            "scenarios": list(scenarios), "status": status}


TIGHT = [100.0 + i * 0.1 for i in range(10)]
WIDE = [1.0, 50.0, 3.0, 90.0, 7.0, 200.0, 2.0, 60.0, 5.0, 120.0]


def _one(records, criteria):
    return {(a.scenario, a.system, a.metric): a for a in repetitions.assess(records, criteria, POLICY)}


def test_a_tight_cell_converges_and_a_wide_one_continues() -> None:
    crit = [_criterion("c", "m", "t", "r")]
    got = _one(_records("s", "t", "m", WIDE) + _records("s", "r", "m", TIGHT), crit)
    assert got[("s", "r", "m")].status == "converged"
    assert got[("s", "t", "m")].status == "continue"


def test_a_constant_cell_has_converged_rather_than_running_to_the_cap() -> None:
    got = _one(_records("s", "t", "m", [0.0] * 10), [_criterion("c", "m", "t")])
    assert got[("s", "t", "m")].status == "converged"


def test_a_censored_cell_counts_values_not_runs() -> None:
    got = _one(_records("s", "t", "m", TIGHT[:6], runs=10), [_criterion("c", "m", "t")])
    cell = got[("s", "t", "m")]
    assert (cell.status, cell.runs, cell.values) == ("continue", 10, 6)
    capped = _one(_records("s", "t", "m", TIGHT[:6], runs=40), [_criterion("c", "m", "t")])
    assert capped[("s", "t", "m")].status == "max_n_without_convergence"


def test_a_zero_point_estimate_is_left_out_of_the_decision() -> None:
    sample = [0.0] * 6 + [1.0, 1.0, 1.0, 1.0]  # median 0, p95 1 with no spread above it
    cell = _one(_records("s", "t", "m", sample), [_criterion("c", "m", "t")])[("s", "t", "m")]
    assert cell.fractions["median"] is None
    assert cell.fractions["p95"] is not None


def test_invalid_runs_are_counted_as_runs_but_never_as_values() -> None:
    records = _records("s", "t", "m", TIGHT) + [
        RunRecord(run_id="s__t__rep011", system="t", scenario="s", seed=0, git_sha="0000000synthetic",
                  started_at="2026-10-02T00:00:00Z", metrics={"m": 1e9}, fidelity={"valid": False}),
    ]
    cell = _one(records, [_criterion("c", "m", "t")])[("s", "t", "m")]
    assert (cell.runs, cell.values, cell.status) == (11, 10, "converged")


def test_next_round_brings_the_partner_and_ignores_exploratory_criteria() -> None:
    crit = [
        _criterion("conf", "m", "t", "r"),
        _criterion("expl", "x", "u", "v", status="exploratory"),
    ]
    records = (_records("s", "t", "m", WIDE) + _records("s", "r", "m", TIGHT)
               + _records("s", "u", "x", WIDE) + _records("s", "v", "x", WIDE))
    plan = repetitions.next_round(repetitions.assess(records, crit, POLICY), crit, POLICY)
    assert plan == {"s": {"cells": ["s__r", "s__t"], "minimum_per_cell": 12}}


def test_next_round_is_empty_when_every_confirmatory_cell_is_settled() -> None:
    crit = [_criterion("c", "m", "t", "r")]
    records = _records("s", "t", "m", TIGHT) + _records("s", "r", "m", TIGHT)
    assert repetitions.next_round(repetitions.assess(records, crit, POLICY), crit, POLICY) == {}


def test_a_cell_at_the_cap_is_not_selected_again() -> None:
    crit = [_criterion("c", "m", "t", "r")]
    records = _records("s", "t", "m", WIDE * 4) + _records("s", "r", "m", TIGHT)
    plan = repetitions.next_round(repetitions.assess(records, crit, POLICY), crit, POLICY)
    assert plan == {}


# --- campaign.adaptive -------------------------------------------------------


def _write(out: Path, records) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for r in records:
        (out / f"{r.run_id}.json").write_text(json.dumps({
            "run_id": r.run_id, "system": r.system, "scenario": r.scenario, "seed": r.seed,
            "git_sha": r.git_sha, "started_at": r.started_at, "metrics": r.metrics, "fidelity": r.fidelity,
        }))


def _setup(tmp_path: Path):
    matrix = tmp_path / "run-matrix.json"
    matrix.write_text(json.dumps({"repetition_policy": {
        "minimum_per_cell": 10, "maximum_per_cell": 40, "convergence_targets": {"median": 0.1, "p95": 0.2},
    }}))
    prereg = tmp_path / "pre-registration.json"
    prereg.write_text(json.dumps({"criteria": [_criterion("c", "m", "t", "r")]}))
    out = tmp_path / "out"
    _write(out, _records("s", "t", "m", WIDE) + _records("s", "r", "m", TIGHT))
    return out, str(matrix), str(prereg)


def test_a_round_is_recorded_before_it_runs_and_completion_is_marked(tmp_path) -> None:
    out, matrix, prereg = _setup(tmp_path)
    calls = []

    def harness(extra):
        rounds = json.loads((out / "_campaign" / adaptive.ROUNDS_FILE).read_text())
        assert rounds[-1]["plan"] and "completed_at" not in rounds[-1]  # written first
        calls.append(list(extra))
        _write(out, _records("s", "t", "m", TIGHT + [100.0, 100.1]))  # the round tightens the cell
        return 0

    assert adaptive.run_rounds(out, seed=7, matrix=matrix, preregistration=prereg, run_harness=harness) == 0
    assert calls == [["--only", "s__r,s__t", "--minimum-per-cell", "12", "--campaign-id",
                      "campaign-seed7-adaptive-r01-s"]]
    assert (out / "_campaign" / "ADAPTIVE_COMPLETE").exists()


def test_an_interrupted_round_is_finished_as_decided_not_re_decided(tmp_path) -> None:
    out, matrix, prereg = _setup(tmp_path)
    assert adaptive.run_rounds(out, seed=7, matrix=matrix, preregistration=prereg, run_harness=lambda e: 3) == 3
    # The data now says nothing more is needed; the recorded round still runs.
    _write(out, _records("s", "t", "m", TIGHT))
    calls = []
    assert adaptive.run_rounds(
        out, seed=7, matrix=matrix, preregistration=prereg, run_harness=lambda e: calls.append(e) or 0,
    ) == 0
    assert len(calls) == 1 and calls[0][1] == "s__r,s__t"
    rounds = json.loads((out / "_campaign" / adaptive.ROUNDS_FILE).read_text())
    assert len(rounds) == 1 and rounds[0]["completed_at"]
