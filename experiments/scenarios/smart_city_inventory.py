"""Generate the explicit, scaled Smart City Twin Instance inventory.

The pinned ``ktwin-smart-cities-dtd`` sample has the 24 identities represented
here, but four of its instance files omit CRD-required relationship targets.
This is a documented, thesis-authored *slice* of that sample: retain only
relationships whose targets exist in the six-interface slice, correct their
names/types against the corresponding TwinInterface declarations, and share
the one sample Device between the ten Streetlights. It is not an unmodified
copy of the upstream workload.

Each neighbourhood gets its own identities and relationships. Neighbourhood
one retains the upstream names so the already-deployed local objects can be
updated in place. Additional neighbourhoods append ``-nbNNN``.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

SOURCE_COMMIT = "dd4d55b9702f6ada55f0e1f91f03a085526a818c"
HERE = Path(__file__).resolve().parent

COUNTS = {
    "ngsi-ld-city-parkingspot": 1,
    "city-pole": 10,
    "ngsi-ld-city-streetlight": 10,
    "ngsi-ld-city-offstreetparking": 1,
    "ngsi-ld-city-device": 1,
    "s4city-city-neighborhood": 1,
}


def _identity(interface: str, ordinal: int, neighbourhood: int) -> str:
    base = f"{interface}-{ordinal:03d}"
    return base if neighbourhood == 1 else f"{base}-nb{neighbourhood:03d}"


def _relationship(name: str, interface: str, ordinal: int, neighbourhood: int) -> dict[str, str]:
    return {
        "name": name,
        "interface": interface,
        "instance": _identity(interface, ordinal, neighbourhood),
    }


def build(neighbourhoods: int) -> dict:
    if neighbourhoods not in (1, 5):
        raise ValueError("only the declared one- and five-neighbourhood slices are supported")
    items = []
    for neighbourhood in range(1, neighbourhoods + 1):
        for interface, count in COUNTS.items():
            for ordinal in range(1, count + 1):
                links: list[dict[str, str]] = []
                if interface == "city-pole":
                    links = [
                        _relationship("refNeighborhood", "s4city-city-neighborhood", 1, neighbourhood),
                        _relationship("refStreetlight", "ngsi-ld-city-streetlight", ordinal, neighbourhood),
                    ]
                elif interface == "ngsi-ld-city-streetlight":
                    links = [_relationship("refDevice", "ngsi-ld-city-device", 1, neighbourhood)]
                elif interface == "ngsi-ld-city-offstreetparking":
                    links = [_relationship("refParkingSpot", "ngsi-ld-city-parkingspot", 1, neighbourhood)]
                elif interface == "ngsi-ld-city-parkingspot":
                    links = [
                        _relationship("refOffStreetParking", "ngsi-ld-city-offstreetparking", 1, neighbourhood),
                        _relationship("refdevice", "ngsi-ld-city-device", 1, neighbourhood),
                    ]
                items.append({
                    "apiVersion": "dtd.ktwin/v0",
                    "kind": "TwinInstance",
                    "metadata": {
                        "name": _identity(interface, ordinal, neighbourhood),
                        "namespace": "ktwin",
                    },
                    "spec": {
                        "interface": interface,
                        "twinInstanceRelationships": links,
                    },
                })
    inventory = {"apiVersion": "v1", "kind": "List", "items": items}
    validate(inventory, neighbourhoods)
    return inventory


def validate(inventory: dict, neighbourhoods: int) -> None:
    items = inventory["items"]
    by_name = {item["metadata"]["name"]: item for item in items}
    if len(by_name) != len(items):
        raise ValueError("duplicate Twin Instance identity")
    actual = Counter(item["spec"]["interface"] for item in items)
    expected = {interface: count * neighbourhoods for interface, count in COUNTS.items()}
    if dict(actual) != expected:
        raise ValueError(f"inventory counts {dict(actual)} differ from {expected}")
    for item in items:
        for link in item["spec"]["twinInstanceRelationships"]:
            target = by_name.get(link["instance"])
            if target is None or target["spec"]["interface"] != link["interface"]:
                raise ValueError(f"unresolved or mistyped relationship: {item['metadata']['name']} -> {link}")


def path_for(neighbourhoods: int) -> Path:
    return HERE / f"smart-city-{neighbourhoods}n-instances.json"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="check committed generated inventories")
    args = parser.parse_args()
    for neighbourhoods in (1, 5):
        path = path_for(neighbourhoods)
        content = json.dumps(build(neighbourhoods), indent=2) + "\n"
        if args.check:
            if not path.exists() or path.read_text() != content:
                raise SystemExit(f"{path} differs from generated inventory")
        else:
            path.write_text(content)
        print(f"{path}: {24 * neighbourhoods} validated instances")


if __name__ == "__main__":
    main()
