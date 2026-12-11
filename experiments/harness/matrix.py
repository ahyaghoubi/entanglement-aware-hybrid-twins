"""Load and validate the run matrix, and expand it deterministically into an
ordered run plan.

Three JSON files, read together (docs/evaluation.md 'Baselines', 'Workload &
use case', 'Load generation & benchmarking tooling', 'Method & rigour'):

- ``experiments/matrix/systems.json`` -- the systems under comparison.
- ``experiments/matrix/scenarios.json`` -- load shapes and degradation events.
- ``experiments/matrix/run-matrix.json`` -- the cross-product cells,
  repetition policy and interleaving policy.

Optionally, ``experiments/scenarios/*.json`` -- workload definitions
(twin-interface inventories) and degradation-injector definitions -- are
loaded too and cross-checked against ``scenarios.json``'s ``workload`` and
``degradation_injector.ref`` fields.

Every loader rejects unknown top-level and per-item keys (a typo in a JSON
file fails loudly, not silently), and :func:`load_bundle` rejects any cell
whose ``system``/``scenario`` id does not resolve.

:func:`expand_plan` is the deterministic part: given a seed, it turns the
cross-product cells into an ordered list of :class:`PlannedRun` entries,
applying the A/B/B/A interleaving and randomisation-block structure
docs/evaluation.md's 'Method & rigour' requires -- see its docstring for the
exact algorithm.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

__all__ = [
    "Cell",
    "InterleavingPolicy",
    "InjectorDef",
    "MatrixBundle",
    "MatrixError",
    "PlannedRun",
    "RepetitionPolicy",
    "RunMatrix",
    "ScenarioDef",
    "SystemDef",
    "TwinInterfaceDef",
    "WorkloadDef",
    "expand_plan",
    "load_bundle",
    "load_injectors",
    "load_run_matrix",
    "load_scenarios",
    "load_systems",
    "load_workloads",
    "loaded_interfaces",
    "primary_loaded_interface",
]

DEFAULT_LOAD_INTERFACE = "ngsi-ld-city-parkingspot"


class MatrixError(ValueError):
    """Raised when a matrix file, or a cross-reference between them, is invalid."""


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class SystemDef:
    id: str
    label: str
    role: str  # "baseline" | "sut"
    contingent: bool
    selects: dict
    primary_reference: bool = False
    notes: str = ""
    doc_ref: str = ""


@dataclass(frozen=True)
class ScenarioDef:
    id: str
    kind: str  # "load_shape" | "degradation"
    label: str
    workload: str
    contingent: bool
    duration_seconds: float
    arrival_rate_profile: dict | None
    degradation_injector: dict | None
    seed_policy: dict
    serves: dict
    generator: dict
    doc_ref: str = ""
    # Campaign 2: how long after the stimulus a reaction still counts; a run
    # with none by then is censored (reaction_censored = 1), never given the
    # horizon as a value (ADR-0018).
    reaction_horizon_seconds: float | None = None
    note: str = ""
    # Campaign 4 (ADR-0040 Decision 4): the twin pods' shared CPU budget, a
    # Kubernetes quantity computed by harness.budget and passed to apply.sh
    # as --cpu-budget. None: no budget, and apply.sh removes any quota.
    cpu_budget: str | None = None
    # Values that are stand-ins until a pilot measures them (for example
    # "device capacity"). load_bundle refuses a run matrix naming a scenario
    # while any remain.
    placeholders: tuple[str, ...] = ()


def loaded_interfaces(generator: Mapping[str, Any] | None) -> list[str]:
    """The interfaces a Smart City scenario loads, in declared order.

    ``generator.queue.load_interfaces`` (campaign 4, several loaded twins)
    wins; otherwise the single ``load_interface`` of campaigns 2 and 3,
    defaulting to the parking spot."""
    queue = (generator or {}).get("queue") or {}
    entries = queue.get("load_interfaces")
    if entries:
        return [entry["interface"] for entry in entries]
    return [queue.get("load_interface", DEFAULT_LOAD_INTERFACE)]


def primary_loaded_interface(generator: Mapping[str, Any] | None) -> str:
    """The loaded interface the scenario's top-level ``arrival_rate_profile``
    describes, and that every single-interface metric reads: the first."""
    return loaded_interfaces(generator)[0]


@dataclass(frozen=True)
class Cell:
    id: str
    system: str
    scenario: str


@dataclass(frozen=True)
class RepetitionPolicy:
    minimum_per_cell: int
    adaptive: bool
    convergence_targets: dict
    maximum_per_cell: int | None
    doc_ref: str = ""
    # Campaign 2: a fixed n per scenario from the power analysis (ADR-0031),
    # overriding minimum_per_cell for the scenarios it names.
    minimum_per_scenario: dict = field(default_factory=dict)


@dataclass(frozen=True)
class InterleavingPolicy:
    pattern: str
    description: str = ""
    # Campaign 2: run block k of every scenario before block k+1 of any, so
    # no scenario is confined to particular days (campaign 1's day-to-day
    # drift explained 10-46% of residual variance, and scenario was
    # confounded with date). Run IDs, seeds and ABBA order are unchanged.
    scenario_rotation: bool = False


@dataclass(frozen=True)
class RunMatrix:
    version: int
    repetition_policy: RepetitionPolicy
    interleaving: InterleavingPolicy
    cells: tuple[Cell, ...]


@dataclass(frozen=True)
class TwinInterfaceDef:
    name: str
    direction: str  # "pt_to_dt" | "dt_to_pt"
    desired_timeliness_td_seconds: float
    nominal_update_period_seconds: float | None = None
    heartbeat_period_seconds: float | None = None
    showcase: bool = False
    doc_ref: str = ""


@dataclass(frozen=True)
class WorkloadDef:
    id: str
    label: str
    neighbourhoods: int
    twin_interfaces: tuple[TwinInterfaceDef, ...]
    showcase: bool = False
    baseline_comparable: bool = True
    campaign_ready: bool = True
    doc_ref: str = ""


@dataclass(frozen=True)
class InjectorDef:
    """One reusable degradation-injector definition.

    Everything past ``label`` was present in the registry file and discarded
    on load until 13/09/2026, when :mod:`harness.inject` started executing
    these rather than only validating them: the fraction of publishers to
    drop and the netem profile to apply are the definitions' operative
    content, not annotation.
    """

    id: str
    type: str
    label: str
    default_target_fraction: float | None = None
    recovery: str = ""
    netem_profile_ref: str = ""
    description: str = ""
    default_factor: float | None = None
    doc_ref: str = ""


@dataclass(frozen=True)
class MatrixBundle:
    systems: dict[str, SystemDef]
    scenarios: dict[str, ScenarioDef]
    run_matrix: RunMatrix
    workloads: dict[str, WorkloadDef] = field(default_factory=dict)
    injectors: dict[str, InjectorDef] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Loading (JSON in, schema-checked data classes out)
# --------------------------------------------------------------------------- #

_SYSTEM_KEYS = {"id", "label", "role", "contingent", "selects", "primary_reference", "notes", "doc_ref"}
_SYSTEM_REQUIRED = {"id", "label", "role", "contingent", "selects"}
_ROLES = {"baseline", "sut"}

_SCENARIO_KEYS = {
    "id", "kind", "label", "workload", "contingent", "duration_seconds",
    "arrival_rate_profile", "degradation_injector", "seed_policy", "serves",
    "generator", "doc_ref", "reaction_horizon_seconds", "note", "cpu_budget", "placeholders",
}
_LOAD_INTERFACE_KEYS = {"interface", "work_ms", "capacity_hz", "arrival_rate_profile", "note"}
# What apply.sh's --cpu-budget accepts.
_CPU_QUANTITY = re.compile(r"^[0-9]+(\.[0-9]+)?m?$")
_SCENARIO_REQUIRED = {
    "id", "kind", "label", "workload", "contingent", "duration_seconds",
    "seed_policy", "serves", "generator",
}
_SCENARIO_KINDS = {"load_shape", "degradation"}

_CELL_KEYS = {"id", "system", "scenario"}

_RUN_MATRIX_KEYS = {"version", "note", "repetition_policy", "interleaving", "cells"}
_REPETITION_KEYS = {
    "minimum_per_cell", "adaptive", "convergence_targets", "maximum_per_cell", "doc_ref", "minimum_per_scenario",
}
_INTERLEAVING_KEYS = {"pattern", "description", "scenario_rotation"}

_TWIN_INTERFACE_KEYS = {
    "name", "direction", "desired_timeliness_td_seconds", "nominal_update_period_seconds",
    "heartbeat_period_seconds", "showcase", "doc_ref",
}
_TWIN_INTERFACE_REQUIRED = {"name", "direction", "desired_timeliness_td_seconds"}
_DIRECTIONS = {"pt_to_dt", "dt_to_pt"}

_WORKLOAD_KEYS = {
    "id", "label", "neighbourhoods", "instances_per_neighbourhood", "time_compression",
    "twin_interfaces", "showcase", "baseline_comparable", "campaign_ready", "note", "doc_ref",
}
_WORKLOAD_REQUIRED = {"id", "label", "neighbourhoods", "twin_interfaces"}

_INJECTOR_KEYS = {
    "id", "type", "label", "default_target_fraction", "recovery", "netem_profile_ref",
    "description", "doc_ref", "default_factor",
}
_INJECTOR_REQUIRED = {"id", "type", "label"}


def _positive_int_map(raw: Any, *, source: str) -> dict:
    if not isinstance(raw, Mapping) or any(
        isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in raw.values()
    ):
        raise MatrixError(f"{source}: 'minimum_per_scenario' must map scenario ids to positive integers")
    return dict(raw)


def _reject_unknown_keys(obj: Mapping, allowed: set[str], required: set[str], *, source: str) -> None:
    if not isinstance(obj, Mapping):
        raise MatrixError(f"{source}: expected an object, got {type(obj).__name__}")
    unknown = set(obj) - allowed
    if unknown:
        raise MatrixError(f"{source}: unknown key(s) {sorted(unknown)}; allowed: {sorted(allowed)}")
    missing = required - set(obj)
    if missing:
        raise MatrixError(f"{source}: missing required key(s) {sorted(missing)}")


def _read_json(path: str | Path) -> dict:
    p = Path(path)
    if not p.exists():
        raise MatrixError(f"path does not exist: {p}")
    try:
        data = json.loads(p.read_text())
    except json.JSONDecodeError as exc:
        raise MatrixError(f"{p}: invalid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise MatrixError(f"{p}: top level must be a JSON object")
    return data


def load_systems(path: str | Path) -> dict[str, SystemDef]:
    """Load and validate ``systems.json``. Rejects unknown keys and duplicate ids."""
    data = _read_json(path)
    _reject_unknown_keys(data, {"version", "note", "systems"}, {"systems"}, source=str(path))
    items = data["systems"]
    if not isinstance(items, list) or not items:
        raise MatrixError(f"{path}: 'systems' must be a non-empty list")
    out: dict[str, SystemDef] = {}
    for index, raw in enumerate(items):
        source = f"{path}[systems][{index}]"
        _reject_unknown_keys(raw, _SYSTEM_KEYS, _SYSTEM_REQUIRED, source=source)
        system_id = raw["id"]
        if not isinstance(system_id, str) or not system_id:
            raise MatrixError(f"{source}: 'id' must be a non-empty string")
        if system_id in out:
            raise MatrixError(f"{source}: duplicate system id {system_id!r}")
        if raw["role"] not in _ROLES:
            raise MatrixError(f"{source}: 'role' must be one of {sorted(_ROLES)}, got {raw['role']!r}")
        if not isinstance(raw["contingent"], bool):
            raise MatrixError(f"{source}: 'contingent' must be a boolean")
        if not isinstance(raw["selects"], Mapping):
            raise MatrixError(f"{source}: 'selects' must be an object")
        out[system_id] = SystemDef(
            id=system_id,
            label=raw["label"],
            role=raw["role"],
            contingent=raw["contingent"],
            selects=dict(raw["selects"]),
            primary_reference=bool(raw.get("primary_reference", False)),
            notes=raw.get("notes", ""),
            doc_ref=raw.get("doc_ref", ""),
        )
    return out


def load_scenarios(path: str | Path) -> dict[str, ScenarioDef]:
    """Load and validate ``scenarios.json``. Rejects unknown keys and duplicate ids."""
    data = _read_json(path)
    _reject_unknown_keys(data, {"version", "note", "scenarios"}, {"scenarios"}, source=str(path))
    items = data["scenarios"]
    if not isinstance(items, list) or not items:
        raise MatrixError(f"{path}: 'scenarios' must be a non-empty list")
    out: dict[str, ScenarioDef] = {}
    for index, raw in enumerate(items):
        source = f"{path}[scenarios][{index}]"
        _reject_unknown_keys(raw, _SCENARIO_KEYS, _SCENARIO_REQUIRED, source=source)
        scenario_id = raw["id"]
        if not isinstance(scenario_id, str) or not scenario_id:
            raise MatrixError(f"{source}: 'id' must be a non-empty string")
        if scenario_id in out:
            raise MatrixError(f"{source}: duplicate scenario id {scenario_id!r}")
        if raw["kind"] not in _SCENARIO_KINDS:
            raise MatrixError(f"{source}: 'kind' must be one of {sorted(_SCENARIO_KINDS)}")
        if not isinstance(raw["contingent"], bool):
            raise MatrixError(f"{source}: 'contingent' must be a boolean")
        duration = raw["duration_seconds"]
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) or duration <= 0:
            raise MatrixError(f"{source}: 'duration_seconds' must be a positive number")
        if not isinstance(raw["serves"], Mapping) or "rqs" not in raw["serves"] or "hypotheses" not in raw["serves"]:
            raise MatrixError(f"{source}: 'serves' must be an object with 'rqs' and 'hypotheses'")
        if not isinstance(raw["generator"], Mapping):
            raise MatrixError(f"{source}: 'generator' must be an object")
        _check_load_interfaces(raw["generator"], source=source)
        cpu_budget = raw.get("cpu_budget")
        if cpu_budget is not None and (not isinstance(cpu_budget, str) or not _CPU_QUANTITY.match(cpu_budget)):
            raise MatrixError(f"{source}: 'cpu_budget' must be a CPU quantity string such as '3' or '3025m'")
        placeholders = raw.get("placeholders", [])
        if not isinstance(placeholders, list) or not all(isinstance(p, str) and p for p in placeholders):
            raise MatrixError(f"{source}: 'placeholders' must be a list of non-empty strings")
        out[scenario_id] = ScenarioDef(
            id=scenario_id,
            kind=raw["kind"],
            label=raw["label"],
            workload=raw["workload"],
            contingent=raw["contingent"],
            duration_seconds=float(duration),
            arrival_rate_profile=raw.get("arrival_rate_profile"),
            degradation_injector=raw.get("degradation_injector"),
            seed_policy=dict(raw["seed_policy"]),
            serves=dict(raw["serves"]),
            generator=dict(raw["generator"]),
            doc_ref=raw.get("doc_ref", ""),
            reaction_horizon_seconds=(
                float(raw["reaction_horizon_seconds"]) if raw.get("reaction_horizon_seconds") is not None else None
            ),
            note=raw.get("note", ""),
            cpu_budget=cpu_budget,
            placeholders=tuple(placeholders),
        )
    return out


def _check_load_interfaces(generator: Mapping, *, source: str) -> None:
    """``generator.queue.load_interfaces``: one entry per loaded twin, each
    with its own ``work_ms`` and (after the first, whose profile is the
    scenario's ``arrival_rate_profile``) its own load-only profile."""
    queue = generator.get("queue") or {}
    if "load_interfaces" not in queue:
        return
    entries = queue["load_interfaces"]
    if not isinstance(entries, list) or not entries:
        raise MatrixError(f"{source}: 'generator.queue.load_interfaces' must be a non-empty list")
    if "load_interface" in queue or "work_ms" in queue:
        raise MatrixError(
            f"{source}: 'load_interfaces' replaces 'load_interface' and 'work_ms'; give each entry its own"
        )
    seen: set[str] = set()
    for index, entry in enumerate(entries):
        where = f"{source}[generator][queue][load_interfaces][{index}]"
        _reject_unknown_keys(entry, _LOAD_INTERFACE_KEYS, {"interface"}, source=where)
        name = entry["interface"]
        if not isinstance(name, str) or not name or name in seen:
            raise MatrixError(f"{where}: 'interface' must be a unique non-empty string")
        seen.add(name)
        profile = entry.get("arrival_rate_profile")
        if index == 0 and profile is not None:
            raise MatrixError(f"{where}: the first loaded interface's profile is the scenario's arrival_rate_profile")
        if profile is not None and not (isinstance(profile, Mapping) and profile.get("rate_is_load_only")):
            raise MatrixError(f"{where}: a loaded interface's own profile must be rate_is_load_only")


def load_run_matrix(path: str | Path) -> RunMatrix:
    """Load and validate ``run-matrix.json``. Does not resolve cell references
    against systems/scenarios -- that is :func:`load_bundle`'s job, since
    this function only has the one file in front of it."""
    data = _read_json(path)
    _reject_unknown_keys(data, _RUN_MATRIX_KEYS, {"version", "repetition_policy", "interleaving", "cells"}, source=str(path))

    rep_raw = data["repetition_policy"]
    _reject_unknown_keys(rep_raw, _REPETITION_KEYS, {"minimum_per_cell", "adaptive"}, source=f"{path}[repetition_policy]")
    minimum = rep_raw["minimum_per_cell"]
    if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 1:
        raise MatrixError(f"{path}[repetition_policy]: 'minimum_per_cell' must be a positive integer")
    repetition_policy = RepetitionPolicy(
        minimum_per_cell=minimum,
        adaptive=bool(rep_raw["adaptive"]),
        convergence_targets=dict(rep_raw.get("convergence_targets", {})),
        maximum_per_cell=rep_raw.get("maximum_per_cell"),
        doc_ref=rep_raw.get("doc_ref", ""),
        minimum_per_scenario=_positive_int_map(rep_raw.get("minimum_per_scenario", {}), source=str(path)),
    )

    inter_raw = data["interleaving"]
    _reject_unknown_keys(inter_raw, _INTERLEAVING_KEYS, {"pattern"}, source=f"{path}[interleaving]")
    interleaving = InterleavingPolicy(
        pattern=inter_raw["pattern"], description=inter_raw.get("description", ""),
        scenario_rotation=bool(inter_raw.get("scenario_rotation", False)),
    )

    cells_raw = data["cells"]
    if not isinstance(cells_raw, list) or not cells_raw:
        raise MatrixError(f"{path}: 'cells' must be a non-empty list")
    seen_ids: set[str] = set()
    cells: list[Cell] = []
    for index, raw in enumerate(cells_raw):
        source = f"{path}[cells][{index}]"
        _reject_unknown_keys(raw, _CELL_KEYS, _CELL_KEYS, source=source)
        cell_id = raw["id"]
        if cell_id in seen_ids:
            raise MatrixError(f"{source}: duplicate cell id {cell_id!r}")
        seen_ids.add(cell_id)
        cells.append(Cell(id=cell_id, system=raw["system"], scenario=raw["scenario"]))

    return RunMatrix(
        version=int(data.get("version", 1)),
        repetition_policy=repetition_policy,
        interleaving=interleaving,
        cells=tuple(cells),
    )


def _load_twin_interfaces(raw_list, *, source: str) -> tuple[TwinInterfaceDef, ...]:
    if not isinstance(raw_list, list) or not raw_list:
        raise MatrixError(f"{source}: 'twin_interfaces' must be a non-empty list")
    out = []
    for index, raw in enumerate(raw_list):
        item_source = f"{source}[twin_interfaces][{index}]"
        _reject_unknown_keys(raw, _TWIN_INTERFACE_KEYS, _TWIN_INTERFACE_REQUIRED, source=item_source)
        if raw["direction"] not in _DIRECTIONS:
            raise MatrixError(f"{item_source}: 'direction' must be one of {sorted(_DIRECTIONS)}")
        out.append(
            TwinInterfaceDef(
                name=raw["name"],
                direction=raw["direction"],
                desired_timeliness_td_seconds=float(raw["desired_timeliness_td_seconds"]),
                nominal_update_period_seconds=(
                    float(raw["nominal_update_period_seconds"])
                    if raw.get("nominal_update_period_seconds") is not None
                    else None
                ),
                heartbeat_period_seconds=(
                    float(raw["heartbeat_period_seconds"]) if raw.get("heartbeat_period_seconds") is not None else None
                ),
                showcase=bool(raw.get("showcase", False)),
                doc_ref=raw.get("doc_ref", ""),
            )
        )
    return tuple(out)


def load_workloads(dir_path: str | Path) -> dict[str, WorkloadDef]:
    """Load every workload definition (a file with a 'twin_interfaces' key)
    under ``dir_path`` (``experiments/scenarios/``)."""
    d = Path(dir_path)
    if not d.exists():
        raise MatrixError(f"path does not exist: {d}")
    out: dict[str, WorkloadDef] = {}
    for file in sorted(d.glob("*.json")):
        data = _read_json(file)
        if "twin_interfaces" not in data:
            continue  # not a workload file (e.g. degradation-injectors.json)
        _reject_unknown_keys(data, _WORKLOAD_KEYS, _WORKLOAD_REQUIRED, source=str(file))
        workload_id = data["id"]
        if workload_id in out:
            raise MatrixError(f"{file}: duplicate workload id {workload_id!r}")
        out[workload_id] = WorkloadDef(
            id=workload_id,
            label=data["label"],
            neighbourhoods=int(data["neighbourhoods"]),
            twin_interfaces=_load_twin_interfaces(data["twin_interfaces"], source=str(file)),
            showcase=bool(data.get("showcase", False)),
            baseline_comparable=bool(data.get("baseline_comparable", True)),
            campaign_ready=bool(data.get("campaign_ready", True)),
            doc_ref=data.get("doc_ref", ""),
        )
    return out


def load_injectors(path: str | Path) -> dict[str, InjectorDef]:
    """Load ``degradation-injectors.json``."""
    data = _read_json(path)
    _reject_unknown_keys(data, {"note", "injectors"}, {"injectors"}, source=str(path))
    items = data["injectors"]
    if not isinstance(items, list) or not items:
        raise MatrixError(f"{path}: 'injectors' must be a non-empty list")
    out: dict[str, InjectorDef] = {}
    for index, raw in enumerate(items):
        source = f"{path}[injectors][{index}]"
        _reject_unknown_keys(raw, _INJECTOR_KEYS, _INJECTOR_REQUIRED, source=source)
        injector_id = raw["id"]
        if injector_id in out:
            raise MatrixError(f"{source}: duplicate injector id {injector_id!r}")
        fraction = raw.get("default_target_fraction")
        if fraction is not None and not (isinstance(fraction, (int, float)) and 0.0 < float(fraction) < 1.0):
            raise MatrixError(
                f"{source}: 'default_target_fraction' must be strictly between 0 and 1, got {fraction!r}"
            )
        out[injector_id] = InjectorDef(
            id=injector_id,
            type=raw["type"],
            label=raw["label"],
            default_target_fraction=None if fraction is None else float(fraction),
            recovery=raw.get("recovery", ""),
            netem_profile_ref=raw.get("netem_profile_ref", ""),
            description=raw.get("description", ""),
            doc_ref=raw.get("doc_ref", ""),
            default_factor=None if raw.get("default_factor") is None else float(raw["default_factor"]),
        )
    return out


def load_bundle(
    *,
    systems_path: str | Path,
    scenarios_path: str | Path,
    run_matrix_path: str | Path,
    scenarios_dir: str | Path | None = None,
    injectors_path: str | Path | None = None,
) -> MatrixBundle:
    """Load all matrix files and validate every cross-reference.

    Rejects: unknown keys anywhere (each loader above), a cell referencing an
    unknown system or scenario, a scenario referencing an unknown workload
    (only checked when ``scenarios_dir`` is given), and a scenario's
    ``degradation_injector.ref`` referencing an unknown injector (only
    checked when ``injectors_path`` is given).
    """
    systems = load_systems(systems_path)
    scenarios = load_scenarios(scenarios_path)
    run_matrix = load_run_matrix(run_matrix_path)

    for cell in run_matrix.cells:
        if cell.system not in systems:
            raise MatrixError(f"run-matrix cell {cell.id!r} references unknown system {cell.system!r}")
        if cell.scenario not in scenarios:
            raise MatrixError(f"run-matrix cell {cell.id!r} references unknown scenario {cell.scenario!r}")
        if scenarios[cell.scenario].placeholders:
            # A plan built on a stand-in value would measure the stand-in.
            raise MatrixError(
                f"run-matrix cell {cell.id!r} names scenario {cell.scenario!r}, which still has placeholder "
                f"value(s) {list(scenarios[cell.scenario].placeholders)}; measure them first"
            )

    workloads: dict[str, WorkloadDef] = {}
    if scenarios_dir is not None:
        workloads = load_workloads(scenarios_dir)
        for scenario in scenarios.values():
            if scenario.workload not in workloads:
                raise MatrixError(
                    f"scenario {scenario.id!r} references unknown workload {scenario.workload!r} "
                    f"(looked in {scenarios_dir})"
                )

    injectors: dict[str, InjectorDef] = {}
    if injectors_path is not None:
        injectors = load_injectors(injectors_path)
        for scenario in scenarios.values():
            if scenario.degradation_injector is not None:
                ref = scenario.degradation_injector.get("ref")
                if ref is not None and ref not in injectors:
                    raise MatrixError(
                        f"scenario {scenario.id!r} references unknown degradation injector {ref!r}"
                    )

    return MatrixBundle(
        systems=systems, scenarios=scenarios, run_matrix=run_matrix, workloads=workloads, injectors=injectors
    )


# --------------------------------------------------------------------------- #
# Deterministic expansion
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class PlannedRun:
    """One run in the expanded, ordered campaign plan."""

    run_id: str
    cell_id: str
    system: str
    scenario: str
    seed: int
    block_index: int
    position_in_block: int
    repetition_index: int


def _stable_rng(*parts: object) -> random.Random:
    """A ``random.Random`` seeded deterministically from ``parts``.

    ``random.Random(a)`` for a non-int ``a`` hashes it via SHA-512
    internally (CPython's documented behaviour), which -- unlike the
    built-in ``hash()`` for strings -- is stable across processes and runs
    regardless of ``PYTHONHASHSEED``. Joining the parts with a separator
    that cannot itself appear inside an id (ids are validated to be plain
    strings; ``"\\x00"`` is never a legal id character here) keeps distinct
    part-tuples from colliding.
    """
    key = "\x00".join(str(part) for part in parts)
    return random.Random(key)


def expand_plan(
    bundle: MatrixBundle,
    *,
    seed: int,
    include_contingent_systems: bool = False,
    include_contingent_scenarios: bool = False,
    minimum_override: int | None = None,
    only_cell: str | None = None,
) -> list[PlannedRun]:
    """Expand ``bundle`` into a deterministic, ordered run plan.

    Algorithm (docs/evaluation.md 'Method & rigour'):

    1. Contingent systems/scenarios are dropped unless explicitly included
       (a contingent system or scenario is descoped by default, matching
       ADR-0006's "anything descoped must be reported as descoped" -- here,
       simply not planned).
    2. Cells are grouped by scenario. Within a scenario, the active systems
       (sorted by id for a stable base order) are gathered.
    3. Runs are generated in repetition **blocks**. Each block: derive a
       block-specific RNG from ``(seed, scenario.id, block_index)``, shuffle
       the system order with it, then run that order forward and
       immediately reversed -- ``forward + list(reversed(forward))``. This
       is the general form of A/B/B/A: for two systems it *is* exactly
       A,B,B,A (or B,A,A,B, an equally valid instance of the same
       alternating pattern); for N systems every system still appears
       exactly twice per block, symmetric about the block's midpoint, so
       thermal drift/page-cache/background effects across the block load
       onto every arm equally.
    4. Every run within one block shares one arrival-sequence seed (derived
       from ``(seed, scenario.id, block_index, "arrival")``) -- "identical
       arrival sequence within an A/B pair ... seeds varied across blocks".
    5. Blocks repeat until every system active in that scenario has
       accumulated at least ``minimum_per_cell`` runs (each block
       contributes exactly 2 runs per system, so the achieved count may
       exceed the minimum slightly when it is odd -- this only ever
       over-provisions the pre-declared floor, never under-provisions it).
    6. Scenarios are processed in sorted-id order for a fully deterministic
       overall plan; ``only_cell`` filters the final list to one cell (for
       ``--only`` / targeted re-runs) after expansion, so the seed/ordering
       semantics are identical whether or not it is used.
    """
    active_systems = {
        sid: s for sid, s in bundle.systems.items() if include_contingent_systems or not s.contingent
    }
    active_scenarios = {
        scid: sc for scid, sc in bundle.scenarios.items() if include_contingent_scenarios or not sc.contingent
    }
    minimum_per_cell = minimum_override or bundle.run_matrix.repetition_policy.minimum_per_cell
    if minimum_per_cell < 1:
        raise MatrixError("minimum_per_cell must be >= 1")

    cells_by_scenario: dict[str, list[Cell]] = {}
    for cell in bundle.run_matrix.cells:
        if cell.system not in active_systems or cell.scenario not in active_scenarios:
            continue
        cells_by_scenario.setdefault(cell.scenario, []).append(cell)

    planned: list[PlannedRun] = []
    policy = bundle.run_matrix.repetition_policy
    for scenario_id in sorted(cells_by_scenario):
        scenario_systems = sorted({cell.system for cell in cells_by_scenario[scenario_id]})
        if not scenario_systems:
            continue
        scenario_minimum = minimum_override or policy.minimum_per_scenario.get(scenario_id, minimum_per_cell)
        repetition_counter: dict[str, int] = {sid: 0 for sid in scenario_systems}
        block_index = 0
        while any(count < scenario_minimum for count in repetition_counter.values()):
            order_rng = _stable_rng(seed, scenario_id, block_index, "order")
            forward = list(scenario_systems)
            order_rng.shuffle(forward)
            sequence = forward + list(reversed(forward))

            arrival_rng = _stable_rng(seed, scenario_id, block_index, "arrival")
            block_seed = arrival_rng.getrandbits(32)

            for position, system_id in enumerate(sequence):
                repetition_counter[system_id] += 1
                cell_id = f"{scenario_id}__{system_id}"
                run_id = f"{cell_id}__rep{repetition_counter[system_id]:03d}"
                planned.append(
                    PlannedRun(
                        run_id=run_id,
                        cell_id=cell_id,
                        system=system_id,
                        scenario=scenario_id,
                        seed=block_seed,
                        block_index=block_index,
                        position_in_block=position,
                        repetition_index=repetition_counter[system_id],
                    )
                )
            block_index += 1

    if bundle.run_matrix.interleaving.scenario_rotation:
        scenario_rank = {scid: i for i, scid in enumerate(sorted(cells_by_scenario))}
        planned.sort(key=lambda run: (run.block_index, scenario_rank[run.scenario], run.position_in_block))

    if only_cell is not None:
        # One cell id, or several comma-separated: an adaptive round
        # (campaign.adaptive) runs one block for a chosen subset of cells.
        wanted = {cell.strip() for cell in only_cell.split(",") if cell.strip()}
        planned = [run for run in planned if run.cell_id in wanted]
    return planned
