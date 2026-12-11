"""Reset every Knative Revision's min-scale to its Service template's (ADR-0035).

The EAC sets a serverless twin's warm floor on the serving Revision's own
``autoscaling.knative.dev/min-scale`` annotation, so Knative rolls no new
revision. That annotation outlives the run: without this reset, a floor left
by an EAC arm would carry into the next run, ``ktwin-vanilla`` included.
apply.sh runs it on every arm, before every run.

Each Revision gets the value its Knative Service's template declares now, or
loses the annotation if the template has none. Standard library only; reads
and writes through ``kubectl``.

    python3 reset_warm_floors.py --namespace ktwin [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from typing import Any, Callable, Sequence

ANNOTATION = "autoscaling.knative.dev/min-scale"
SERVICE_LABEL = "serving.knative.dev/service"


def plan_resets(services: dict[str, Any], revisions: dict[str, Any]) -> list[tuple[str, str | None]]:
    """(revision, wanted value or None to remove) for every Revision that differs."""
    wanted_by_service: dict[str, str | None] = {}
    for svc in services.get("items", []):
        annotations = (((svc.get("spec") or {}).get("template") or {}).get("metadata") or {}).get("annotations") or {}
        wanted_by_service[svc["metadata"]["name"]] = annotations.get(ANNOTATION)
    resets: list[tuple[str, str | None]] = []
    for rev in revisions.get("items", []):
        meta = rev.get("metadata") or {}
        service = (meta.get("labels") or {}).get(SERVICE_LABEL)
        if service not in wanted_by_service:
            continue
        wanted = wanted_by_service[service]
        if (meta.get("annotations") or {}).get(ANNOTATION) != wanted:
            resets.append((meta["name"], wanted))
    return resets


def _kubectl(args: Sequence[str]) -> str:
    return subprocess.run(["kubectl", *args], capture_output=True, text=True, check=True).stdout


def main(argv: Sequence[str] | None = None, kubectl: Callable[[Sequence[str]], str] = _kubectl) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    ns = ["-n", args.namespace]
    services = json.loads(kubectl(["get", "ksvc", *ns, "-o", "json"]))
    revisions = json.loads(kubectl(["get", "revisions", *ns, "-o", "json"]))
    resets = plan_resets(services, revisions)
    for revision, wanted in resets:
        value = f"{ANNOTATION}={wanted}" if wanted is not None else f"{ANNOTATION}-"
        if args.dry_run:
            print(f"    {revision}: would set {value}", file=sys.stderr)
            continue
        kubectl(["annotate", "revision", revision, *ns, "--overwrite", value])
        print(f"    {revision}: {value}", file=sys.stderr)
    if not resets:
        print("    every revision already at its template's floor", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
