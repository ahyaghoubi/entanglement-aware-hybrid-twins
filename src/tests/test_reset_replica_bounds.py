"""apply.sh's ScaledObject bound reset (findings item 51): every twin
ScaledObject back to the bounds the operator renders from the arm's patch,
so no EAC SetReplicas survives an arm switch."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

OVERLAYS = Path(__file__).resolve().parents[1] / "manifests" / "overlays"
spec = importlib.util.spec_from_file_location("reset_replica_bounds", OVERLAYS / "reset_replica_bounds.py")
reset = importlib.util.module_from_spec(spec)
sys.modules["reset_replica_bounds"] = reset
spec.loader.exec_module(reset)  # type: ignore[union-attr]


def _so(name: str, owner: str | None, low: int, high: int) -> dict:
    refs = [{"kind": "TwinInterface", "name": owner}] if owner else []
    return {"metadata": {"name": name, "ownerReferences": refs},
            "spec": {"minReplicaCount": low, "maxReplicaCount": high}}


def test_rendered_bounds_follow_the_operator_floor_and_defaults() -> None:
    fixed = reset.rendered_bounds((OVERLAYS / "all-microservice" / "twin-interfaces.yaml").read_text())
    assert fixed["ngsi-ld-city-parkingspot"] == (3, 3)
    assert fixed["ngsi-ld-city-device"] == (3, 3)  # placeholder sizing, ADR-0040
    assert fixed["city-pole"] == (1, 1)  # ADR-0040 Decision 5
    reactive = reset.rendered_bounds((OVERLAYS / "ours-rule" / "twin-interfaces.yaml").read_text())
    # minScale null: the operator's microservice floor of one (ADR-0032).
    assert set(reactive.values()) == {(1, 20)}
    old = reset.rendered_bounds((OVERLAYS / "campaign-3" / "all-microservice" / "twin-interfaces.yaml").read_text())
    assert set(old.values()) == {(2, 2)}


def test_an_eac_bound_is_reset_and_matching_or_foreign_objects_are_left_alone() -> None:
    wanted = {"parkingspot": (1, 20), "pole": (2, 2)}
    objects = {"items": [
        _so("parkingspot-scaledobject", "parkingspot", 4, 20),  # EAC raised the floor
        _so("pole-scaledobject", "pole", 2, 2),                 # already right
        _so("unowned", None, 7, 7),                             # not a twin's: untouched
    ]}
    assert reset.plan_resets(wanted, objects) == [("parkingspot-scaledobject", 1, 20)]


def test_main_patches_both_bounds_and_dry_run_writes_nothing() -> None:
    patch = OVERLAYS / "ours-rule" / "twin-interfaces.yaml"
    objects = {"items": [_so("ngsi-ld-city-parkingspot-scaledobject", "ngsi-ld-city-parkingspot", 5, 10)]}
    calls: list[list[str]] = []

    def kubectl(args):
        calls.append(list(args))
        return json.dumps(objects) if args[0] == "get" else ""

    assert reset.main([str(patch), "--namespace", "ktwin", "--dry-run"], kubectl=kubectl) == 0
    assert [c for c in calls if c[0] == "patch"] == []
    assert reset.main([str(patch), "--namespace", "ktwin"], kubectl=kubectl) == 0
    writes = [c for c in calls if c[0] == "patch"]
    assert writes == [[
        "patch", "scaledobjects.keda.sh", "ngsi-ld-city-parkingspot-scaledobject", "-n", "ktwin",
        "--type=merge", "-p", json.dumps({"spec": {"minReplicaCount": 1, "maxReplicaCount": 20}}),
    ]]
