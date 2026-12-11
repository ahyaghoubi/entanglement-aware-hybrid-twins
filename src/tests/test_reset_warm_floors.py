"""apply.sh's warm-floor reset (ADR-0035): every Revision back to its
Knative Service template's min-scale, so no EAC floor survives into the next
run."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "manifests" / "overlays" / "reset_warm_floors.py"
spec = importlib.util.spec_from_file_location("reset_warm_floors", SCRIPT)
reset = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reset)  # type: ignore[union-attr]

KEY = "autoscaling.knative.dev/min-scale"


def _svc(name: str, floor: str | None) -> dict:
    ann = {KEY: floor} if floor is not None else {}
    return {"metadata": {"name": name}, "spec": {"template": {"metadata": {"annotations": ann}}}}


def _rev(name: str, service: str, floor: str | None) -> dict:
    ann = {KEY: floor} if floor is not None else {}
    return {"metadata": {"name": name, "labels": {"serving.knative.dev/service": service}, "annotations": ann}}


def test_an_eac_floor_is_reset_to_the_template_and_matching_ones_are_left_alone() -> None:
    services = {"items": [_svc("parkingspot", "0"), _svc("over", "4"), _svc("bare", None)]}
    revisions = {"items": [
        _rev("parkingspot-00012", "parkingspot", "3"),   # EAC raised it
        _rev("parkingspot-00011", "parkingspot", "0"),   # already right
        _rev("over-00002", "over", "4"),                 # an arm's own floor is kept
        _rev("bare-00001", "bare", "2"),                 # no template value: removed
        _rev("other-00001", "not-a-ksvc", "5"),          # no such Service: untouched
    ]}
    assert reset.plan_resets(services, revisions) == [("parkingspot-00012", "0"), ("bare-00001", None)]


def test_main_annotates_with_overwrite_and_removes_with_a_trailing_dash() -> None:
    calls: list[list[str]] = []
    services = {"items": [_svc("a", "0"), _svc("b", None)]}
    revisions = {"items": [_rev("a-1", "a", "3"), _rev("b-1", "b", "1")]}

    def kubectl(args):
        calls.append(list(args))
        if args[:2] == ["get", "ksvc"]:
            return json.dumps(services)
        if args[:2] == ["get", "revisions"]:
            return json.dumps(revisions)
        return ""

    assert reset.main(["--namespace", "ktwin"], kubectl=kubectl) == 0
    writes = [c for c in calls if c[0] == "annotate"]
    assert writes == [
        ["annotate", "revision", "a-1", "-n", "ktwin", "--overwrite", f"{KEY}=0"],
        ["annotate", "revision", "b-1", "-n", "ktwin", "--overwrite", f"{KEY}-"],
    ]
