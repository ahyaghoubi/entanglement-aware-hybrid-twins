"""Reset every twin ScaledObject's replica bounds to the arm's (findings item 51).

The EAC's ``SetReplicas`` patches a ScaledObject's ``minReplicaCount`` and
``maxReplicaCount`` directly, and the operator deliberately preserves those
writes: it re-asserts the bounds only when the Twin Interface's own
``minScale``/``maxScale`` change (``thesis/last-rendered-replica-bounds``,
src/operator_patch/README.md Sec 9b). So an arm switch that leaves those two
spec fields unchanged, say ``ours-rule`` ending a run in microservice mode
and ``keda-reactive-strongest`` next, would inherit the controller's last
bounds. apply.sh runs this on every arm switch, after the previous arm's EAC
is stopped, so nothing can write them back.

Each ScaledObject owned by a Twin Interface gets the bounds the operator
renders from the arm's ``twin-interfaces.yaml``: ``minScale`` floored at one
replica (ADR-0032, patch 0008), ``maxScale``, and max clamped to at least min
(patch 0004's ``scaledObjectReplicaBounds``). Writing exactly the rendered
values keeps the operator's last-rendered annotation true, so it neither
reverts this write nor is reverted by it. Standard library only; reads and
writes through ``kubectl``.

    python3 reset_replica_bounds.py <overlay>/twin-interfaces.yaml --namespace ktwin [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
from patch_twin_interfaces import build_patches  # noqa: E402

# patch 0008: microservice mode is always-on, so its floor is one replica.
OPERATOR_MIN_FLOOR = 1
# patch 0004: the maximum when a Twin Interface sets no maxScale.
OPERATOR_DEFAULT_MAX = 10


def rendered_bounds(patch_text: str) -> dict[str, tuple[int, int]]:
    """Twin Interface name -> (minReplicaCount, maxReplicaCount) the operator renders."""
    bounds: dict[str, tuple[int, int]] = {}
    for name, body in build_patches(patch_text):
        scaling = ((body["spec"].get("service") or {}).get("autoScaling") or {})
        minimum = max(OPERATOR_MIN_FLOOR, scaling.get("minScale") or 0)
        maximum = scaling.get("maxScale")
        maximum = OPERATOR_DEFAULT_MAX if maximum is None else maximum
        bounds[name] = (minimum, max(minimum, maximum))
    return bounds


def _owner(scaled_object: dict[str, Any]) -> str | None:
    """The Twin Interface that owns this ScaledObject, if one does."""
    for ref in (scaled_object.get("metadata") or {}).get("ownerReferences") or []:
        if ref.get("kind") == "TwinInterface":
            return ref.get("name")
    return None


def plan_resets(
    wanted: dict[str, tuple[int, int]], scaled_objects: dict[str, Any],
) -> list[tuple[str, int, int]]:
    """(ScaledObject, min, max) for every owned ScaledObject whose bounds differ."""
    resets: list[tuple[str, int, int]] = []
    for item in scaled_objects.get("items", []):
        owner = _owner(item)
        if owner not in wanted:
            continue
        minimum, maximum = wanted[owner]
        spec = item.get("spec") or {}
        if (spec.get("minReplicaCount"), spec.get("maxReplicaCount")) != (minimum, maximum):
            resets.append((item["metadata"]["name"], minimum, maximum))
    return resets


def _kubectl(args: Sequence[str]) -> str:
    return subprocess.run(["kubectl", *args], capture_output=True, text=True, check=True).stdout


def main(argv: Sequence[str] | None = None, kubectl: Callable[[Sequence[str]], str] = _kubectl) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("path", help="the arm's twin-interfaces.yaml")
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    wanted = rendered_bounds(Path(args.path).read_text(encoding="utf-8"))
    ns = ["-n", args.namespace]
    scaled_objects = json.loads(kubectl(["get", "scaledobjects.keda.sh", *ns, "-o", "json"]))
    resets = plan_resets(wanted, scaled_objects)
    for name, minimum, maximum in resets:
        if args.dry_run:
            print(f"    {name}: would set {minimum}..{maximum}", file=sys.stderr)
            continue
        body = json.dumps({"spec": {"minReplicaCount": minimum, "maxReplicaCount": maximum}})
        kubectl(["patch", "scaledobjects.keda.sh", name, *ns, "--type=merge", "-p", body])
        print(f"    {name}: {minimum}..{maximum}", file=sys.stderr)
    if not resets:
        print("    every ScaledObject already at the arm's bounds", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
