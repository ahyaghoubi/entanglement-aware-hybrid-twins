"""Campaign 3's run matrix and draft plan v4 (ADR-0036): coherent with each
other, gated on the controller acting, and no margin new to v4."""

from __future__ import annotations

import collections
import json
from pathlib import Path

from analysis.preregistration import load_plan
from harness.matrix import expand_plan, load_bundle

ROOT = Path(__file__).resolve().parents[2]
MATRIX = ROOT / "experiments" / "matrix"
SCENARIO = "smart-city-1n-sustained-overload"


def _bundle():
    return load_bundle(
        systems_path=MATRIX / "systems.json", scenarios_path=MATRIX / "scenarios.json",
        run_matrix_path=MATRIX / "run-matrix-campaign3.json", scenarios_dir=ROOT / "experiments" / "scenarios",
        injectors_path=ROOT / "experiments" / "scenarios" / "degradation-injectors.json",
    )


def test_the_campaign_three_matrix_is_three_arms_of_twenty() -> None:
    plan = expand_plan(_bundle(), seed=1)
    counts = collections.Counter((run.scenario, run.system) for run in plan)
    assert counts == {(SCENARIO, arm): 20 for arm in ("ours-rule", "ktwin-vanilla", "all-microservice")}
    assert not _bundle().run_matrix.repetition_policy.adaptive


def test_the_overload_outlasts_the_switch_trigger_and_the_quiet_outlasts_the_revert_dwell() -> None:
    """ADR-0034's timers (src/eac/knowledge.py): a switch needs arrivals above
    capacity_hz for steady_load_seconds; a revert needs revert_dwell_seconds
    comfortable. The scenario exists to reach both, with room for a cutover."""
    import sys
    sys.path.insert(0, str(ROOT / "src"))
    from eac.knowledge import PolicyConfig

    policy = PolicyConfig()
    scenario = next(s for s in json.loads((MATRIX / "scenarios.json").read_text())["scenarios"]
                    if s["id"] == SCENARIO)
    steps = scenario["arrival_rate_profile"]["steps"]
    capacity = json.loads((ROOT / "src/manifests/overlays/ours-rule/eac-config.json").read_text())[
        "interfaces"]["ngsi-ld-city-parkingspot"]["capacity_hz"]
    base, overload, quiet = steps
    assert base["rate_hz"] < capacity < overload["rate_hz"]
    assert quiet["rate_hz"] < capacity
    # Switch decision, plus the observed ~132 s cutover, plus time to measure the new form.
    assert overload["seconds"] >= policy.steady_load_seconds + 300 + 300
    # ADR-0037: comfort began 250-320 s after the overload in the pilot and the
    # dwell restarts on any ODTE sample below 1.0, so room for one restart.
    assert quiet["seconds"] >= 2 * policy.revert_dwell_seconds + 300
    assert sum(s["seconds"] for s in steps) == scenario["duration_seconds"]


def test_every_confirmatory_v4_criterion_is_runnable_and_gated_on_the_controller_acting() -> None:
    plan = load_plan(MATRIX / "pre-registration-v4.json")
    cells = {(cell.scenario, cell.system) for cell in _bundle().run_matrix.cells}
    for criterion in plan.confirmatory():
        for scenario in criterion.scenarios:
            for arm in filter(None, (criterion.treatment, criterion.reference)):
                assert (scenario, arm) in cells, (criterion.id, scenario, arm)
        if criterion.hypothesis != "manipulation_check":
            assert criterion.depends_on == ("MC-controller-switched-v4",), criterion.id
    assert plan.resamples == 10000


def test_no_v4_margin_is_new() -> None:
    """Written after campaign 2's verdicts were read, so no threshold may be
    chosen now: each v4 criterion uses a margin v3 already registered for the
    same kind of contrast."""
    v3 = {c.id: c for c in load_plan(MATRIX / "pre-registration-v3.json").criteria}
    source = {
        "H5-sustained-cpu-per-event-vs-vanilla-v4": "H5-cpu-seconds-per-event-vs-always-on-v3",
        "H1-sustained-latency-p95-non-inferiority-v4": "H1-latency-p95-non-inferiority-v3",
        "H1-sustained-completion-non-inferiority-v4": "H1-throughput-non-inferiority-v3",
        "H4-sustained-odte-non-inferiority-v4": "NC-dropout-odte-v3",
        "H5-sustained-cpu-per-event-vs-always-on-v4": "H1-cost-proxy-non-inferiority-v3",
        "H5-sustained-joules-per-event-vs-vanilla-v4": "H5-joules-per-event-vs-always-on-v3",
    }
    v4 = {c.id: c for c in load_plan(MATRIX / "pre-registration-v4.json").criteria}
    for new_id, old_id in source.items():
        new, old = v4[new_id], v3[old_id]
        assert (new.kind, new.margin, new.contrast, new.direction) == (
            old.kind, old.margin, old.contrast, old.direction), new_id
    assert all(c.treatment == "ours-rule" for c in v4.values())


def test_plan_v4_is_registered_after_the_pilot() -> None:
    """Registered 03/11/2026 at its own commit, after the controller re-pilot
    (docs/pre-registration.md, "Version 4"); the SHA is the commit holding
    the criteria unchanged."""
    plan = load_plan(MATRIX / "pre-registration-v4.json")
    assert plan.registered_on == "03/11/2026"
    assert plan.git_sha_at_registration == "a7329f9ead6a12d2a4ec5dd2498707f07928bc95"
