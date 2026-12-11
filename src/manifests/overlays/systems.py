"""Generate one kustomize overlay per system in the evaluation matrix.

Run as ``python3 src/manifests/overlays/systems.py`` (no arguments). It is
idempotent: it rewrites every generated file from the declarations below, so
a change to a shared value lands in every arm at once.

TWO PROFILES (07/11/2026, ADR-0038)
===================================

Campaign 4 sizes both execution forms with one utilisation target
(ADR-0038), which changes Twin Interface values that campaigns 2 and 3 ran
with. Both sets are generated, from this one table:

- ``campaign-4`` (the default): ``overlays/<arm>/``. What ``apply.sh <arm>``
  and the harness apply.
- ``campaign-3``: ``overlays/campaign-3/<arm>/``. The values campaigns 2 and
  3 ran with (their overlay output was identical at 4b4c019, a7329f9 and
  3dc1437), so either can be put back on a cluster with
  ``apply.sh <arm> --profile campaign-3`` (or ``OVERLAY_PROFILE=campaign-3``).
  It differs from the files those campaigns applied only in stating values
  they inherited instead of set: Knative ``target: 1`` (the upstream
  ``ktwin-smart-cities-dtd`` value on all six interfaces, campaign-4-findings
  item 1), ``queueLengthTarget: null`` where none was set (operator
  default 20), ``priorityClassName: null`` everywhere and ``resources: null``
  on the device (campaign 4's second loaded interface, ADR-0040). Stated, so
  that switching back from a campaign 4 arm restores them; on a cluster that
  never ran campaign 4 the result is the same state.

WHY A GENERATOR AND NOT SEVEN HAND-WRITTEN DIRECTORIES
======================================================

The seven arms differ in about a dozen values and agree on everything else
-- the same six Twin Interfaces, three measured T_d values, the same collector,
the same broker addresses, the same namespace. Hand-writing them would mean
maintaining the agreement by hand across seven copies, and
docs/evaluation.md's whole comparison rests on the arms being identical
except where they are deliberately not. A silent divergence between two
baselines is a confound that no fidelity monitor would catch and no test
would fail on.

So the *differences* are declared once, here, in one table that fits on a
screen, and everything else is shared by construction. The generated files
are committed (they are what gets applied, and what a reader reviews); this
script is how they stay consistent.

``src/tests/test_manifests.py`` re-runs this generator in a temporary
directory and asserts the committed output matches, so a hand-edit to a
generated file fails the test suite rather than silently drifting.

WHAT AN OVERLAY DOES AND DOES NOT OWN
=====================================

An overlay owns the **additive layer**: the ODTE Collector (every arm), the
EAC (``ours-*`` only), the forecaster (``ours-predictive`` and the
contingent published-forecast arm) and their ConfigMaps.

It does **not** own the six Twin Interfaces. Those are created by the
upstream ``ktwin-smart-cities-dtd`` repository, and kustomize can only patch
resources it also declares. The thesis-authored Twin Instance slice is
declared separately under ``experiments/scenarios/`` (ADR-0020). Each
overlay therefore emits ``twin-interfaces.yaml``: a list of merge patches
that ``apply.sh`` applies with ``kubectl patch --type=merge``. That is an
honest description of what is happening -- these are edits to somebody
else's objects -- rather than a kustomization pretending to own them.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAMESPACE = "ktwin"

# Only physical Smart City publishers are PT-to-DT measurement targets.
# The controlled cadence and derived T_d values are in ADR-0020.
#
# eventing-rabbitmq names each Trigger's consumer queue
# "ktwin.<interface>.<broker-uid>". The UID belongs to the deployed cluster,
# not to this repository, so the EAC config carries a `{broker_uid}`
# placeholder that eac.monitor.RabbitMqClient resolves against the live queue
# list. Until 04/10/2026 this was the bring-up laptop's UID, hardcoded, so on
# the measurement machine every queue the EAC asked for did not exist.

# Campaign 2 (ADR-0030): the campaign 2 cadence
# (experiments/scenarios/smart-city-cadence-c2.json) puts streetlight and
# device at 10 s, and ADR-0020's rule (the largest histogram boundary not
# above a tenth of the period) then gives T_d 1.0 s; parking spot stays at
# 30 s and 2.0 s. Campaign 1 ran 60 s and 5.0 s (git history, fe9a9a8).
INTERFACES: dict[str, dict] = {
    "ngsi-ld-city-parkingspot": {"td_seconds": 2.0, "nominal_period_s": 30.0, "latency_critical": False},
    "ngsi-ld-city-streetlight": {"td_seconds": 1.0, "nominal_period_s": 10.0, "latency_critical": False},
    "ngsi-ld-city-device": {"td_seconds": 1.0, "nominal_period_s": 10.0, "latency_critical": False},
}
# The interface campaign 2 loads, and what it gets in every arm alike
# (ADR-0029/0030). CPU request = limit makes one replica's capacity a
# property of the deployment, so work_ms sets mu1 (and only this interface
# gets it: requests on all six would leave over-provisioned's 48 pods
# unschedulable). capacity_hz is the predictive rule's per-replica capacity,
# mu1 = 14.7/s, measured in the capacity pilot re-run of 05/10/2026 after
# ADR-0032 (calibration, not a result). The microservice form's queue-length
# trigger scales out at one replica's backlog within T_d: mu1 x T_d messages.
LOADED_INTERFACE = "ngsi-ld-city-parkingspot"
LOADED_RESOURCES = {"cpu": "250m", "memory": "256Mi"}
CAPACITY_HZ = {LOADED_INTERFACE: 14.7}
# Every twin Trigger delivers up to this many messages at once. Campaign 1's
# deployed dtdl/ tree set none, so eventing-rabbitmq's default of one in
# flight applied and one replica behaved like eight (04/10/2026); upstream's
# usecases/ trees set 100. Rendered by the operator (patch 0007) in both modes.
TRIGGER_PARALLELISM = 100
ALL_INTERFACES = (
    "ngsi-ld-city-parkingspot", "city-pole", "ngsi-ld-city-streetlight",
    "ngsi-ld-city-offstreetparking", "ngsi-ld-city-device", "s4city-city-neighborhood",
)
# The pinned pole interface spells this target "neighbourhood", while its
# actual TwinInstance links and the real target interface spell "neighborhood".
# The API admits both objects but does not check their graph compatibility.
# This full list is the pinned source list with that one type corrected.
CITY_POLE_RELATIONSHIPS = (
    ("refNeighborhood", "s4city-city-neighborhood", False),
    ("refStreetlight", "ngsi-ld-city-streetlight", True),
    ("refAirQualityObserved", "ngsi-ld-city-airqualityobserved", True),
    ("refNoiseLevel", "ngsi-ld-city-noiselevelobserved", True),
    ("refWeather", "ngsi-ld-city-weatherobserved", True),
    ("refCrowdFlow", "ngsi-ld-city-crowdflowobserved", True),
    ("refEVChargingStation", "ngsi-ld-city-evchargingstation", True),
)
INVENTORY_1N = Path(__file__).resolve().parents[3] / "experiments/scenarios/smart-city-1n-instances.json"

ODTE_TARGET = 0.95

# --------------------------------------------------------------------------- #
# ADR-0038: one utilisation target sizes both execution forms (campaign 4)
# --------------------------------------------------------------------------- #
# rho* is Knative's own default target utilisation, not derived from any
# campaign result. x* is the per-replica in-flight target every scaling signal
# uses: rho*/(1 - rho*) = 2.33 requests in the system per replica at rho*
# (processor sharing), rounded down so neither form is sized leaner than the
# rule. Applied as Knative `target: X_STAR` (serverless form) and KEDA
# `queueLengthTarget: X_STAR` (microservice form) on every interface, and as
# ceil(arrivals / (capacity_hz x rho*)) wherever an arm fixes a replica count.
RHO_STAR = 0.70  # ADR-0038 Decision 1
X_STAR = 2  # ADR-0038 Decision 2: floor(RHO_STAR / (1 - RHO_STAR))
KNATIVE_MAX_SCALE = 20  # upstream Smart City value, unchanged by ADR-0038
# The upstream Smart City demo's Knative concurrency target on all six
# interfaces (ktwin-smart-cities-dtd at dd4d55b, campaign-4-findings item 1):
# what campaigns 2 and 3 ran with, never set by an overlay until campaign 4.
UPSTREAM_KNATIVE_TARGET = 1
# The arrival rates the rho* rule sizes fixed replica counts for, per loaded
# interface: the base and peak steps of smart-city-1n-sustained-overload
# (experiments/matrix/scenarios.json), the rates ADR-0038 Decision 4 names.
# REVERSAL TRIGGER: campaign 4's own scenario is registered with different
# base or peak rates -- change them here and regenerate before registration.
#
# Campaign 4 has a second loaded interface (ADR-0040 Decision 2), the device.
# ITS ENTRY BELOW IS A PLACEHOLDER: its one-replica capacity is measured by the
# calibration pilot (ADR-0040 Decision 6.1), which has not run, and its rates
# follow from that capacity (Decision 3: the same fraction of its own capacity
# as the parking spot's base, and twice its capacity at peak). Until then it
# carries the parking spot's rates and capacity, so that the overlays render
# and the device is sized by the same rule, and nothing more is claimed for
# the numbers. See DEVICE_CAPACITY_PLACEHOLDER.
DEVICE_INTERFACE = "ngsi-ld-city-device"
SIZING_ARRIVALS_HZ: dict[str, dict[str, float]] = {
    "ngsi-ld-city-parkingspot": {"base": 5.9, "peak": 29.4},
    # Measured 07/11/2026 (device capacity pilot, docs/bring-up-log.md): mu1 = 15.4/s;
    # base 0.4 x mu1, peak 2 x mu1, the parking spot's fractions (ADR-0040 Decision 3).
    DEVICE_INTERFACE: {"base": 6.2, "peak": 30.8},
}
# Capacities the rho* rule sizes with. Separate from CAPACITY_HZ, which also
# feeds the EAC's config (identical in both profiles, and what campaigns 2 and
# 3 ran with), so the placeholder never reaches a controller.
SIZING_CAPACITY_HZ: dict[str, float] = {
    **CAPACITY_HZ,
    DEVICE_INTERFACE: 15.4,  # measured 07/11/2026, device capacity pilot
}
# DEVICE_CAPACITY_PLACEHOLDER: True while the device's entries in
# SIZING_ARRIVALS_HZ and SIZING_CAPACITY_HZ are the parking spot's values
# rather than the calibration pilot's measurement. Set it to False in the same
# commit that writes the measured values. CAMPAIGN4_REGISTERED: set it to True
# in the commit that registers campaign 4's plan (v5).
# src/tests/test_manifests.py fails while both are True, and also once
# experiments/matrix/pre-registration-v5.json carries a registration SHA, so a
# placeholder cannot be registered by accident.
DEVICE_CAPACITY_PLACEHOLDER = False
CAMPAIGN4_REGISTERED = False
# Every campaign 4 loaded interface carries LOADED_RESOURCES (ADR-0040
# Decision 2: request = limit 250m on both). Not a placeholder: the
# calibration pilot measures the device's capacity at that limit.
CAMPAIGN4_LOADED_INTERFACES: tuple[str, ...] = tuple(SIZING_ARRIVALS_HZ)
# ADR-0040 Decision 1: every twin pod, in both forms, carries this
# PriorityClass (operator patch 0010, spec.service.priorityClassName), and the
# optional CPU budget (components/cpu-budget/) is scoped to it. Defined by
# src/manifests/platform/campaign4/priorityclass.yaml.
TWIN_PRIORITY_CLASS = "ktwin-twin"


def rho_sized_replicas(arrivals_hz: float, capacity_hz: float) -> int:
    """ADR-0038 Decisions 3 and 4: ceil(arrivals / (capacity_hz x rho*))."""
    return max(1, math.ceil(arrivals_hz / (capacity_hz * RHO_STAR)))


@dataclass(frozen=True)
class Profile:
    """Which campaign's Twin Interface values an overlay set carries."""

    id: str
    subdirectory: str  # "" puts the arms directly under overlays/
    adr0038: bool

    def directory(self, root: Path, system_id: str) -> Path:
        return (root / self.subdirectory / system_id) if self.subdirectory else root / system_id


CAMPAIGN_4 = Profile(id="campaign-4", subdirectory="", adr0038=True)
CAMPAIGN_3 = Profile(id="campaign-3", subdirectory="campaign-3", adr0038=False)
PROFILES: tuple[Profile, ...] = (CAMPAIGN_4, CAMPAIGN_3)


@dataclass(frozen=True)
class System:
    """One arm of the comparison.

    Mirrors the corresponding entry in experiments/matrix/systems.json;
    test_manifests.py asserts the two agree on id, execution mode and the
    eac/forecaster/placement flags, so a change to one that is not made to
    the other fails rather than producing an overlay that silently is not
    the system the matrix says it is.
    """

    id: str
    label: str
    role: str
    execution_mode: str  # "serverless" | "microservice"
    scaling_policy: str  # "queue-length" | "drain-time" | "forecast"
    min_replicas: int | None  # None: clear a previous arm's fixed lower bound
    max_replicas: int | None
    eac_enabled: bool
    forecaster_enabled: bool
    placement_enabled: bool
    contingent: bool = False
    notes: str = ""
    extra_policy: dict = field(default_factory=dict)
    # ADR-0038 Decisions 4 and 5, campaign 4 only: each loaded interface's
    # bounds come from the rho* rule at this SIZING_ARRIVALS_HZ rate instead.
    # "peak" pins min == max (a fixed-replica arm); "base" sets a static
    # min-scale under the usual maxScale (the tuned-serverless arm).
    sized_for: str | None = None
    # ADR-0040 Decision 5, campaign 4 only: an arm sized for the scenario
    # holds every interface that is not loaded at this many replicas.
    unloaded_replicas: int | None = None
    profiles: tuple[str, ...] = ("campaign-4", "campaign-3")

    @property
    def pins_replicas(self) -> bool:
        return self.min_replicas is not None and self.min_replicas == self.max_replicas

    def replica_bounds(self, interface: str, profile: Profile) -> tuple[int | None, int]:
        """(minScale or None, maxScale) this arm patches onto ``interface``."""
        minimum = self.min_replicas
        maximum = self.max_replicas if self.max_replicas is not None else KNATIVE_MAX_SCALE
        if profile.adr0038 and self.sized_for and interface in SIZING_ARRIVALS_HZ:
            sized = rho_sized_replicas(SIZING_ARRIVALS_HZ[interface][self.sized_for], SIZING_CAPACITY_HZ[interface])
            minimum = sized
            if self.sized_for == "peak":
                maximum = sized
        elif profile.adr0038 and self.sized_for and self.unloaded_replicas is not None:
            minimum = maximum = self.unloaded_replicas
        return minimum, maximum


# --------------------------------------------------------------------------- #
# The differences, in one table
# --------------------------------------------------------------------------- #
#
# Replica counts for the three fixed-replica baselines are NOT tuned numbers
# and are not claimed to be. docs/evaluation.md asks for an over- and an
# under-provisioned comparator; the values below are one replica (clearly
# too few for the burst scenario's 160 Hz peak) and eight (clearly more than
# the ramp's 40 Hz mean needs), with `all-microservice` in between at the
# operator's own bootstrap value. REVERSAL TRIGGER: once a real campaign has
# a measured per-replica throughput, set these from it and say so -- until
# then they are declared bracketing values, not measurements. In the
# campaign-4 profile `all-microservice`'s loaded interface is sized by the rho*
# rule from the measured mu1 instead (ADR-0038 Decision 4, `sized_for`).
SYSTEMS: tuple[System, ...] = (
    System(
        id="ktwin-vanilla",
        label="KTWIN vanilla (serverless, Knative KPA)",
        role="baseline",
        execution_mode="serverless",
        scaling_policy="queue-length",  # not rendered at all in serverless mode
        min_replicas=None,
        max_replicas=None,
        eac_enabled=False,
        forecaster_enabled=False,
        placement_enabled=False,
        notes=(
            "The published baseline. Knative's own KPA scales the revision; no "
            "ScaledObject is rendered in serverless mode at all, so scaling_policy "
            "is inert here and is set to the CRD default rather than omitted, so "
            "that switching this interface to microservice mode by hand does not "
            "silently inherit whichever policy the previous arm left behind."
        ),
    ),
    System(
        id="all-microservice",
        label="All-microservice, fixed replicas",
        role="baseline",
        execution_mode="microservice",
        scaling_policy="queue-length",
        min_replicas=2,
        max_replicas=2,
        eac_enabled=False,
        forecaster_enabled=False,
        placement_enabled=False,
        # ADR-0038 Decision 4: campaign 4 pins each loaded interface at
        # ceil(29.4 / (14.7 x 0.70)) = 3 (the device's 3 is a placeholder
        # until its calibration). ADR-0040 Decision 5: the four unloaded
        # interfaces get one replica each, so the arm fits the shared budget
        # (Decision 4 counts one replica per other twin). Campaign 3 keeps 2.
        sized_for="peak",
        unloaded_replicas=1,
        notes=(
            "Always-on, no autoscaling. Realised by pinning KEDA's bounds to "
            "min == max rather than by removing the ScaledObject, which the "
            "operator would recreate -- see src/operator_patch/README.md Sec 9b, "
            "including the reversal trigger if a reviewer holds that 'no "
            "autoscaler' must mean no object. Campaign 4 sizes the loaded "
            "interface for the scenario's peak at rho* (ADR-0038)."
        ),
    ),
    System(
        id="over-provisioned",
        label="Over-provisioned fixed replicas",
        role="baseline",
        execution_mode="microservice",
        scaling_policy="queue-length",
        min_replicas=8,
        max_replicas=8,
        eac_enabled=False,
        forecaster_enabled=False,
        placement_enabled=False,
        notes="Deliberately more replicas than any scenario's mean rate needs; the cost-side bracket.",
    ),
    System(
        id="under-provisioned",
        label="Under-provisioned fixed replicas",
        role="baseline",
        execution_mode="microservice",
        scaling_policy="queue-length",
        min_replicas=1,
        max_replicas=1,
        eac_enabled=False,
        forecaster_enabled=False,
        placement_enabled=False,
        notes="Deliberately too few for the burst scenario's peak; the latency-side bracket.",
    ),
    System(
        id="serverless-tuned",
        label="Serverless tuned to rho* (static min-scale, no controller)",
        role="baseline",
        execution_mode="serverless",
        scaling_policy="queue-length",  # inert in serverless mode, as for ktwin-vanilla
        min_replicas=None,
        max_replicas=None,
        eac_enabled=False,
        forecaster_enabled=False,
        placement_enabled=False,
        # ADR-0038 Decision 5: min-scale ceil(5.9 / (14.7 x 0.70)) = 1 on each
        # loaded interface, target x* everywhere, maxScale 20.
        sized_for="base",
        profiles=("campaign-4",),
        notes=(
            "ADR-0038 Decision 5 and campaign-4-findings item 59: the serverless "
            "form with Knative target x* and a static min-scale sized by rho* for "
            "the base rate on each loaded interface, and no EAC or forecaster. "
            "The settings-only alternative to switching: if the hybrid cannot "
            "beat it, that is RQ2's answer. Campaign 4 only"
        ),
    ),
    System(
        id="keda-reactive-strongest",
        label="KEDA ExpectedQueueConsumptionTime (strongest reactive)",
        role="baseline",
        execution_mode="microservice",
        scaling_policy="drain-time",
        min_replicas=None,
        max_replicas=None,
        eac_enabled=False,
        forecaster_enabled=False,
        placement_enabled=False,
        notes=(
            "docs/evaluation.md Baselines #5: the predictive layer must beat "
            "KEDA's strongest built-in policy, not a queue-length strawman. "
            "REQUIRES the out-of-band Secret ktwin-rabbitmq-management-conn-http "
            "(src/manifests/README.md); without it the ScaledObject never becomes "
            "Ready, loudly."
        ),
    ),
    System(
        id="ours-rule",
        label="Ours, rule-based EAC",
        role="sut",
        execution_mode="serverless",
        scaling_policy="queue-length",
        min_replicas=None,
        max_replicas=None,
        eac_enabled=True,
        forecaster_enabled=False,
        # No edge tier exists (RQ4 undecided); the rule stays implemented but
        # off, rather than described as enabled while unable to act.
        placement_enabled=False,
        notes=(
            "Hybrid: starts serverless and lets the EAC decide, which is what "
            "'hybrid' means operationally -- executionMode is an EAC-writable "
            "field, so an overlay that pinned it would be deciding the thing "
            "under test. forecast_enabled is FALSE explicitly, not merely by "
            "not deploying a forecaster (see PolicyConfig.forecast_enabled)."
        ),
    ),
    System(
        id="ours-predictive",
        label="Ours, predictive EAC + burst guard",
        role="sut",
        execution_mode="serverless",
        scaling_policy="forecast",
        min_replicas=None,
        max_replicas=None,
        eac_enabled=True,
        forecaster_enabled=True,
        placement_enabled=False,
        notes=(
            "As ours-rule plus the forecaster and the forecast KEDA trigger. The "
            "burst guard is in the forecaster/analyse path, not a manifest flag."
        ),
    ),
    System(
        id="published-forecast-reference",
        label="Published forecasting recipe (external reference)",
        role="baseline",
        execution_mode="serverless",
        scaling_policy="forecast",
        min_replicas=None,
        max_replicas=None,
        eac_enabled=False,
        forecaster_enabled=True,
        placement_enabled=False,
        contingent=True,
        notes=(
            "CONTINGENT (experiments/matrix/systems.json). The forecaster runs and "
            "feeds KEDA directly, with no EAC in the loop -- a published-recipe "
            "reference for the forecasting half alone. Generated for completeness; "
            "excluded from a default campaign expansion."
        ),
    ),
)


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #

GENERATED_BANNER = (
    "# GENERATED by src/manifests/overlays/systems.py -- do not edit by hand.\n"
    "# Change the declaration in that file and re-run it; src/tests/test_manifests.py\n"
    "# fails if a generated file here has been edited out of step with it.\n"
    "#\n"
)


# The collector's histogram bucket boundaries. ADR-0005 Decision 4 and
# src/odte_collector/config.py's own validation: every interface's T_d MUST
# be one of these boundaries, because T(T_d, t, O) is read as the empirical
# CDF *at* T_d -- a T_d that falls between two buckets would be interpolated,
# and an interpolated timeliness is a made-up one. `collector_config` asserts
# this rather than trusting the table above to stay in step.
# To 600 s since campaign 2: completion latency includes queueing (ADR-0029).
HISTOGRAM_BUCKETS: tuple[float, ...] = (
    0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0, 600.0,
)
# Campaign 4 only (docs/campaign-4-findings.md item 30): finer edges near the
# latencies the forms differ by. The campaign-3 profile keeps the edges
# campaigns 2 and 3 ran with. Same values as odte_collector.config's
# CAMPAIGN4_LATENCY_EDGES.
CAMPAIGN4_EXTRA_BUCKETS: tuple[float, ...] = (0.075, 0.15, 0.3, 0.75, 1.5, 3.0)


def histogram_buckets(profile: "Profile") -> tuple[float, ...]:
    if profile.adr0038:
        return tuple(sorted(set(HISTOGRAM_BUCKETS) | set(CAMPAIGN4_EXTRA_BUCKETS)))
    return HISTOGRAM_BUCKETS


def collector_config(profile: "Profile | None" = None) -> dict:
    """The collector's own config: identical in every arm, deliberately.

    The instrument must not vary with the thing being measured
    (src/manifests/README.md: the collector "measures every arm
    identically"). It is regenerated per overlay only so that each overlay
    is self-contained and applies in one command.

    Schema matches src/odte_collector/config.py exactly -- field names and
    all -- and `make validate` cross-checks it, so a typo here is a failing
    test rather than a collector that starts and then rejects its own
    ConfigMap at runtime.
    """
    missing = sorted(
        {spec["td_seconds"] for spec in INTERFACES.values()} - set(HISTOGRAM_BUCKETS)
    )
    if missing:
        raise ValueError(
            f"T_d value(s) {missing} are not histogram bucket boundaries; ADR-0005 requires "
            f"an exact boundary at each T_d, or timeliness is read off an interpolation"
        )
    return {
        # Campaign 2 (ADR-0030): 60 s, so ODTE follows a 90 s hold and the
        # controller sees it; with 10 s cadences R still has six updates per
        # window. The harness's lead-in (120 s) covers it.
        "window_seconds": 60,
        "listen_host": "0.0.0.0",
        "listen_port": 8080,
        "histogram_buckets": list(histogram_buckets(profile) if profile is not None else HISTOGRAM_BUCKETS),
        "interfaces": {
            name: {
                "desired_timeliness_td": spec["td_seconds"],
                "nominal_update_period": spec["nominal_period_s"],
                # PT->DT only. ADR-0008: PT->DT is the controlled variable;
                # DT->PT is reported for the showcase twin alone, which is
                # not one of these six upstream Smart City interfaces.
                "enable_dt_to_pt": False,
            }
            for name, spec in INTERFACES.items()
        },
        "instance_interface_map": {
            item["metadata"]["name"]: item["spec"]["interface"]
            for item in json.loads(INVENTORY_1N.read_text())["items"]
            if item["spec"]["interface"] in INTERFACES
        },
        "interface_parent_map": {},
    }


def collection_config() -> dict:
    """The campaign harness's own collection config for this arm.

    Generated here, alongside the EAC's, so that the **per-twin ODTE targets
    have exactly one source**. H4's decision metric
    (``odte_ge_target_fraction``) compares each interface's measured
    entanglement against its own target, and the controller acts on the same
    comparison -- if the harness and the controller disagreed about a
    target, the measurement would not be measuring what the controller was
    controlling, and nobody would be able to tell from either artefact alone.
    ``src/tests/test_manifests.py`` asserts the two agree.

    Identical in every arm, like the collector config and for the same
    reason: the instrument must not vary with the thing being measured.
    """
    return {
        "note": (
            "Generated by src/manifests/overlays/systems.py. Passed to the harness as "
            "`--collection-config`. prometheus_base_url assumes the harness runs on the host "
            "with a port-forward; change it, not the targets, to retarget a cluster."
        ),
        "prometheus_base_url": "http://127.0.0.1:19090",
        "namespace": NAMESPACE,
        "direction": "pt_to_dt",
        "step": "15s",
        "odte_targets": {name: ODTE_TARGET for name in INTERFACES},
    }


def eac_config(system: System, profile: "Profile | None" = None) -> dict:
    # Campaign 4 (ADR-0040): the device is a loaded twin too, so the controller
    # needs its measured capacity to size floors and cutover replicas.
    capacity = SIZING_CAPACITY_HZ if (profile is None or profile.adr0038) else CAPACITY_HZ
    return {
        "interfaces": {
            name: {
                "odte_target": ODTE_TARGET,
                "desired_timeliness_td": spec["td_seconds"],
                # One replica: microservice mode is always-on, and the
                # operator floors its ScaledObject at 1 (ADR-0032); a
                # release to 0 would only be clamped back.
                "min_replicas": system.min_replicas if system.min_replicas is not None else 1,
                "max_replicas": system.max_replicas if system.max_replicas is not None else 10,
                "latency_critical": spec["latency_critical"],
                "allowed_modes": ["serverless", "microservice"],
                "queue_name": f"ktwin.{name}.{{broker_uid}}",
                "queue_vhost": "/",
                "initial_mode": system.execution_mode,
                "initial_tier": "cloud",
                **({"capacity_hz": capacity[name]} if name in capacity else {}),
            }
            for name, spec in INTERFACES.items()
        },
        "graph": {name: [] for name in INTERFACES},
        "policy": {
            "placement_enabled": system.placement_enabled,
            "forecast_enabled": system.forecaster_enabled,
            **system.extra_policy,
        },
        "prometheus": {"base_url": f"http://prometheus-operated.{NAMESPACE}.svc.cluster.local:9090"},
        "rabbitmq": {
            "base_url": f"http://rabbitmq.{NAMESPACE}.svc.cluster.local:15672",
            "username_env": "RABBITMQ_MANAGEMENT_USERNAME",
            "password_env": "RABBITMQ_MANAGEMENT_PASSWORD",
        },
        "forecaster": {"base_url": f"http://forecaster.{NAMESPACE}.svc.cluster.local:8082"},
        "kubernetes": {
            "namespace": NAMESPACE,
            "api": {
                "twin_interface_group": "dtd.ktwin",
                "twin_interface_version": "v0",
                "twin_interface_plural": "twininterfaces",
            },
        },
        # 15 s since campaign 2: four ticks make the 60 s sustained-breach
        # window (eac/knowledge.py PolicyConfig derivation).
        "period_seconds": 15,
        "jitter_seconds": 3,
    }


def twin_interface_patches(system: System, profile: Profile = CAMPAIGN_4) -> str:
    """One merge patch per Twin Interface, as a multi-document YAML file.

    Applied by apply.sh with `kubectl patch --type=merge`, NOT by kustomize:
    these objects belong to the upstream ktwin-smart-cities-dtd repository
    and this repository does not fork them (see the module docstring).
    """
    docs: list[str] = []
    for name in ALL_INTERFACES:
        spec = INTERFACES.get(name)
        lines = [
            f"# {name}",
            "apiVersion: dtd.ktwin/v0",
            "kind: TwinInterface",
            "metadata:",
            f"  name: {name}",
            f"  namespace: {NAMESPACE}",
            "spec:",
            f"  executionMode: {system.execution_mode}",
            f"  scalingPolicy: {system.scaling_policy}",
            "  odteTargets:" if spec else "  odteTargets: null",
            "  placementPolicy:",
            "    tier: cloud",
            f"    latencyCritical: {str(spec['latency_critical'] if spec else False).lower()}",
        ]
        if spec:
            lines[lines.index("  odteTargets:") + 1:lines.index("  odteTargets:") + 1] = [
                f"    odteTarget: {ODTE_TARGET}",
                f"    desiredTimelinessSeconds: {spec['td_seconds']}",
            ]
        if name == "city-pole":
            lines += ["  relationships: " + json.dumps([
                {"name": relation_name, "interface": target, **({"aggregateData": True} if aggregate else {})}
                for relation_name, target, aggregate in CITY_POLE_RELATIONSHIPS
            ], separators=(",", ":"))]
        # ADR-0039's cutover floor, written by the controller, is never carried
        # from one arm into the next. Campaign 4 only: the CRD campaigns 2
        # and 3 ran with has no such field.
        if profile.adr0038:
            lines += ["  cutoverReplicas: null"]
        # A merge patch preserves omitted nested fields. Every arm must
        # therefore reset both bounds, or a fixed-replica arm contaminates
        # the next reactive arm in the A/B/B/A run order. The Smart City
        # upstream sample has maxScale=20 and no minScale on all six TIs.
        minimum, maximum = system.replica_bounds(name, profile)
        # Both scaling signals too, on every interface in every arm, so an arm
        # switch always resets them (ADR-0038 Decision 2). Campaign 3's values
        # are the upstream Knative target, and mu1 x T_d messages on the loaded
        # interface only (ADR-0032) with the operator default elsewhere.
        if profile.adr0038:
            knative_target, queue_target = X_STAR, X_STAR
        else:
            knative_target = UPSTREAM_KNATIVE_TARGET
            queue_target = round(CAPACITY_HZ[name] * spec["td_seconds"]) if name == LOADED_INTERFACE else "null"
        # Every value every time: a merge patch merges into the block, and
        # block style because patch_twin_interfaces.py rejects flow style.
        lines += [
            "  service:",
            "    autoScaling:",
            f"      minScale: {minimum if minimum is not None else 'null'}",
            f"      maxScale: {maximum}",
            f"      parallelism: {TRIGGER_PARALLELISM}",
            f"      target: {knative_target}",
            f"      queueLengthTarget: {queue_target}",
        ]
        # ADR-0040 Decision 1: the twin PriorityClass the campaign 4 budget is
        # scoped to, on every interface in every arm. Campaigns 2 and 3 set
        # none; null removes it when switching back.
        lines += [f"    priorityClassName: {TWIN_PRIORITY_CLASS if profile.adr0038 else 'null'}"]
        # Campaign 4: EVERY twin carries request = limit 250m, not only the
        # loaded ones. A ResourceQuota on requests.cpu rejects any pod in its
        # scope that declares no CPU request, so the four unloaded twins would
        # never start under the budget (found 07/11/2026 merging patch 0010),
        # and ADR-0040 Decision 4 already counts every twin pod at its request.
        loaded = tuple(ALL_INTERFACES) if profile.adr0038 else (LOADED_INTERFACE,)
        if name in loaded:
            lines += [
                "    resources:",
                "      requests:",
                f"        cpu: {LOADED_RESOURCES['cpu']}",
                f"        memory: {LOADED_RESOURCES['memory']}",
                "      limits:",
                f"        cpu: {LOADED_RESOURCES['cpu']}",
                f"        memory: {LOADED_RESOURCES['memory']}",
            ]
        else:
            # Campaign-3 profile: every interface campaign 4 gave resources
            # (all but the campaign 3 loaded one) gets the template's own,
            # empty, resources back.
            lines += ["    resources: null"]
        docs.append("\n".join(lines))
    header = (
        GENERATED_BANNER
        + f"# Twin Interface configuration for system `{system.id}`, profile `{profile.id}`.\n"
        + "#\n"
        + "# Applied by apply.sh with `kubectl patch --type=merge`, one object at a\n"
        + "# time -- NOT by kustomize, which can only patch resources it also\n"
        + "# declares. These six objects are created by the upstream\n"
        + "# ktwin-smart-cities-dtd repository and this repository does not fork\n"
        + "# them; patching somebody else's objects is what is actually happening\n"
        + "# here, so that is what these files say.\n"
        + "#\n"
        + "# A merge patch on `spec` leaves every field not named here untouched.\n"
        + "# The pinned city-pole relationship target has one corrected spelling\n"
        + "# (ADR-0020); other properties and the container template stay intact.\n"
    )
    return header + "---\n" + "\n---\n".join(docs) + "\n"


def kustomization(system: System, profile: Profile = CAMPAIGN_4) -> str:
    up = "../" * (3 if profile.subdirectory else 2)
    resources = [f"{up}collector"]
    if system.eac_enabled:
        resources.append(f"{up}eac")
    if system.forecaster_enabled:
        resources.append(f"{up}forecaster")

    lines = [
        GENERATED_BANNER.rstrip("\n#").rstrip(),
        "#",
        f"# System: {system.id} -- {system.label}",
        f"# Role:   {system.role}" + ("  (CONTINGENT)" if system.contingent else ""),
        f"# Profile: {profile.id}",
        "#",
    ]
    for chunk in system.notes.split(". "):
        chunk = chunk.strip()
        if chunk:
            lines.append(f"# {chunk.rstrip('.')}.")
    lines += [
        "#",
        "# The Twin Interfaces themselves are configured by twin-interfaces.yaml,",
        "# applied separately by apply.sh -- see systems.py's module docstring.",
        "apiVersion: kustomize.config.k8s.io/v1beta1",
        "kind: Kustomization",
        f"namespace: {NAMESPACE}",
        "resources:",
    ]
    lines += [f"  - {r}" for r in resources]
    lines += [
        "configMapGenerator:",
        "  - name: odte-collector-config",
        "    files:",
        "      - config.json=collector-config.json",
    ]
    if system.eac_enabled:
        lines += [
            "  - name: eac-config",
            "    files:",
            "      - config.json=eac-config.json",
        ]
    lines += [
        "generatorOptions:",
        "  # The Deployments reference these ConfigMaps by their plain names;",
        "  # a content hash suffix would break that reference.",
        "  disableNameSuffixHash: true",
        "",
    ]
    return "\n".join(lines)


def write(path: Path, content: str) -> bool:
    existing = path.read_text(encoding="utf-8") if path.exists() else None
    if existing == content:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return True


def overlays() -> list[tuple[Profile, System]]:
    """Every (profile, arm) pair that has an overlay directory."""
    return [(profile, system) for profile in PROFILES for system in SYSTEMS if profile.id in system.profiles]


def generate(root: Path = HERE) -> list[Path]:
    """Write every overlay under ``root``; returns the paths written."""
    written: list[Path] = []
    for profile, system in overlays():
        directory = profile.directory(root, system.id)
        files = {
            "kustomization.yaml": kustomization(system, profile),
            "collector-config.json": json.dumps(collector_config(profile), indent=2) + "\n",
            "collection-config.json": json.dumps(collection_config(), indent=2) + "\n",
            "twin-interfaces.yaml": twin_interface_patches(system, profile),
        }
        if system.eac_enabled:
            files["eac-config.json"] = json.dumps(eac_config(system, profile), indent=2) + "\n"
        for filename, content in files.items():
            path = directory / filename
            if write(path, content):
                written.append(path)
    return written


if __name__ == "__main__":
    for path in generate():
        print(f"wrote {path.relative_to(HERE.parent.parent.parent)}")
