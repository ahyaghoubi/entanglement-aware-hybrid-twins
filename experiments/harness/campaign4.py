"""Campaign 4 run-record metrics (docs/campaign-4-findings.md, items 26 to 33,
46 to 48, 62 and 64).

Everything here is ADDITIVE. No metric that a registered campaign 2 or 3
criterion reads changes its definition: where a better definition exists it
gets a new name and the old one stays in the record beside it, so campaign 2
and 3 records are scored exactly as registered and campaign 4 records carry
both. ADR-0016 applies throughout: an input that was not measured is
``unavailable`` with its reason, never a number.

What is new, by finding:

- **Cost (item 27)**: pod-seconds, ready pod-seconds, requested CPU
  core-seconds and memory GB-seconds (requested and working set), per twin
  interface and in total, from kube-state-metrics and cAdvisor.
- **Churn and cold starts (item 62)**: pod starts per interface inside the
  window from ``kube_pod_created`` (not a post-window ``kubectl`` listing, so
  pods created and removed inside the window are counted), and an unbiased
  creation-to-Ready time beside the survivor-biased
  ``cold_start_to_serving_time``.
- **Queue depth (item 31)**: per-queue ready AND unacknowledged series.
- **Broker and event-store CPU (items 32, 64)**: a per-component CPU
  breakdown that names RabbitMQ, the event store, Scylla and Redis (all in
  the SUT namespace, so the campaign 2 platform breakdown never saw them).
- **Per-run series, phases and settings (item 33)**: the rehearsal series,
  per-phase latency/ODTE/CPU from the scenario's own step profile, and the
  Knative/KEDA scaling settings read at window start.
- **Counter edges (items 46, 47)**: counter differences from raw samples at
  the window edges with reset handling, beside the ``increase()`` values.
- **Interventions (item 26)**: ``k3s`` and status-subresource writes no
  longer count as a person; every managedFields entry in the window is logged.
- **Quota (item 9 of the campaign 4 harness brief)**: ResourceQuota used vs
  hard, FailedCreate events, and dispatcher Deployment revisions.
- **H4 on the loaded interface (item 28, 48)**: the loaded interface's ODTE
  fraction in the stress phase and its share of events completed within T_d.

THE ONE TWIN-POD SELECTOR. Every per-interface cost, churn and CPU figure
attributes a pod to a Twin Interface through :func:`twin_pod_map_query` and
nothing else. A serverless twin's pods are a Knative revision labelled
``serving.knative.dev/service=<interface>`` (queue-proxy is a container of the
same pod, so it is included); a microservice twin's pods carry
``ktwin/twin-interface=<interface>``. Either label naming a twin interface
selects the pod; the per-Trigger ``-dispatcher-`` pods are excluded by name
(they carry neither label, and are excluded anyway in case that changes).
Selecting by pod-name prefix, as campaign 2's ``twin_pod_cpu_seconds`` does,
is kept only where the old definition must be reproduced.

Called from :func:`harness.live.collect_live_run_data`; standard library only.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Callable, Iterable, Mapping, Sequence

from ktwin_common.httpclient import HttpClient, HttpError
from ktwin_common.promtext import format_bucket_bound
from ktwin_common.timeutil import parse_rfc3339

from . import campaign2, collect
from .live import CollectionConfig, Measurement, _unavailable
from .runner import CommandRunner

__all__ = [
    "AUTOMATED_MANAGERS_V4",
    "CAMPAIGN4_METRICS",
    "EAC_ONLY_METRICS",
    "DEFAULT_LOADED_INTERFACE",
    "collect_campaign4",
    "count_out_of_band_writes_v4",
    "counter_delta",
    "histogram_quantile",
    "profile_phases",
    "read_scaling_settings",
    "secondary_loaded_metric_names",
    "twin_pod_map_query",
]

DEFAULT_LOADED_INTERFACE = "ngsi-ld-city-parkingspot"

# Every scalar this module adds to a run record's ``metrics``, in record
# order. ``run.py`` lists them as candidates (omitted when unavailable, as
# every metric is) and its dry-run synthesiser fabricates each one.
CAMPAIGN4_METRICS: tuple[str, ...] = (
    # cost (item 27)
    "twin_pod_seconds", "twin_pod_seconds_loaded",
    "twin_ready_pod_seconds", "twin_ready_pod_seconds_loaded",
    "twin_requested_cpu_core_seconds", "twin_requested_cpu_core_seconds_loaded",
    "twin_requested_memory_gb_seconds", "twin_requested_memory_gb_seconds_loaded",
    "twin_working_set_memory_gb_seconds", "twin_working_set_memory_gb_seconds_loaded",
    # churn and cold starts (item 62)
    "pod_starts", "pod_starts_loaded", "pod_starts_never_ready", "cold_start_to_ready_time_unbiased",
    # CPU: raw edges, broker, event store (items 32, 47, 64)
    "twin_pod_cpu_seconds_raw_edges", "twin_cpu_seconds_raw_edges", "twin_cpu_seconds_with_broker_raw_edges",
    "twin_cpu_seconds_loaded_raw_edges", "rabbitmq_cpu_seconds", "event_store_cpu_seconds",
    # queues (item 31)
    "loaded_queue_ready_max", "loaded_queue_unacked_max",
    # completions (item 47)
    "completions_increase_legacy", "completions_raw_edges", "completions_loaded_raw_edges",
    "processed_rate_hz_raw_edges", "completion_ratio_raw_edges",
    # EAC (items 46, 47)
    "eac_actions_raw_edges",
    # stress phase and H4 on the loaded interface (items 28, 33, 48)
    "e2e_latency_ms_p50_loaded_stress", "e2e_latency_ms_p95_loaded_stress", "e2e_latency_ms_p99_loaded_stress",
    "odte_ge_target_fraction_loaded_stress", "odte_ge_target_fraction_loaded_stress_weakest_instance",
    "within_td_share_loaded_stress", "within_td_per_published_loaded",
    # quota and dispatcher revisions
    "quota_saturated_seconds", "failed_create_events",
    "dispatcher_generation_changes", "dispatcher_replicasets_created",
    # interventions (item 26)
    "manual_interventions_v4",
)
# Present only for an arm that runs an EAC: absent, never 0, otherwise.
EAC_ONLY_METRICS: tuple[str, ...] = ("eac_actions_raw_edges",)

# Item 26: k3s's own Deployment status writes were counted as a person in
# campaign 2 (deviation 5). Status-subresource writes are excluded by the
# entry's own ``subresource`` field, not by manager name.
AUTOMATED_MANAGERS_V4: tuple[str, ...] = (*campaign2.AUTOMATED_MANAGERS, "k3s")

# Components whose CPU the campaign 2 breakdown never saw because they run in
# the SUT namespace, selected by pod name (they are StatefulSets/Knative
# services this repository deploys under fixed names).
SUT_NAMESPACE_COMPONENTS: dict[str, str] = {
    "rabbitmq": r"rabbitmq-server-.*",
    "event_store": r"event-store-.*",
    "scylla": r".*scylla.*",
    "redis": r".*redis.*",
}
# Platform namespaces for the broker side: the eventing-rabbitmq controllers
# and the RabbitMQ Cluster Operator, on top of campaign 2's four.
EXTRA_PLATFORM_NAMESPACES: tuple[str, ...] = ("knative-eventing", "rabbitmq-system")

# Raw samples are fetched this far before the window, so a counter's last
# value before the window opens is known (Prometheus's own staleness delta).
EDGE_LOOKBACK_SECONDS = 300.0

_SETTINGS_SECRET_HINTS = ("host", "password", "connection", "secret", "token", "uri", "url")


# --------------------------------------------------------------------------- #
# Prometheus helpers
# --------------------------------------------------------------------------- #


def _finite(value: float) -> bool:
    return not (math.isnan(value) or math.isinf(value))


def _range(http: HttpClient, query: str, start: float, end: float, step: str) -> list[tuple[dict, list[tuple[float, float]]]]:
    result = collect.query_range(http, query, start, end, step=step)
    return [(labels, [(t, v) for t, v in points if _finite(v)]) for labels, points in result.series]


def _instant(http: HttpClient, query: str, at: float) -> list[tuple[dict, list[tuple[float, float]]]]:
    """``/api/v1/query`` at ``at``. A vector answer becomes one point per
    series; a matrix answer (a range-vector selector) keeps every RAW sample,
    which is the point of using it: no step, no extrapolation."""
    payload = http.get_json("api/v1/query", params={"query": query, "time": at})
    if payload.get("status") != "success":
        raise ValueError(f"Prometheus query did not succeed: {payload}")
    data = payload.get("data", {})
    kind = data.get("resultType")
    out: list[tuple[dict, list[tuple[float, float]]]] = []
    for entry in data.get("result", []):
        labels = dict(entry.get("metric", {}))
        if kind == "vector":
            ts, value = entry.get("value", [at, "NaN"])
            points = [(float(ts), float(value))]
        elif kind == "matrix":
            points = [(float(ts), float(value)) for ts, value in entry.get("values", [])]
        else:
            raise ValueError(f"unexpected resultType {kind!r}")
        out.append((labels, sorted((t, v) for t, v in points if _finite(v))))
    return out


def _seconds(value: float) -> str:
    return f"{max(int(math.ceil(value)), 1)}s"


def _regex_escape_promql(text: str) -> str:
    # PromQL string literals need a doubled backslash for a regex escape.
    return re.escape(text).replace("\\", "\\\\")


# --------------------------------------------------------------------------- #
# The one twin-pod selector
# --------------------------------------------------------------------------- #


def twin_pod_map_query(namespace: str, interfaces: Sequence[str], *, window: str | None = None) -> str:
    """PromQL for ``{namespace, pod, iface} = 1`` per twin pod, both forms.

    ``window`` (``"900s"``) wraps the label series in ``max_over_time`` so
    every pod that existed at ANY point in the window is returned, from raw
    samples; without it the map is an instant vector for a step-grid query.
    """
    names = "|".join(sorted(interfaces))

    def labelled(label: str) -> str:
        inner = (f'kube_pod_labels{{namespace="{namespace}",{label}=~"{names}",'
                 f'pod!~".*-dispatcher-.*"}}')
        if window:
            inner = f"max_over_time({inner}[{window}])"
        return f'label_replace({inner}, "iface", "$1", "{label}", "(.*)")'

    return (f"max by (namespace, pod, iface) ("
            f"{labelled('label_serving_knative_dev_service')} or "
            f"{labelled('label_ktwin_twin_interface')})")


def _pod_map(http: HttpClient, namespace: str, interfaces: Sequence[str], *, at: float, window: str) -> dict[str, str]:
    """``pod -> interface`` for every twin pod that existed in the window."""
    query = twin_pod_map_query(namespace, interfaces, window=window)
    return {labels["pod"]: labels["iface"] for labels, _points in _instant(http, query, at)
            if labels.get("pod") and labels.get("iface")}


# --------------------------------------------------------------------------- #
# Counter edges (items 46, 47)
# --------------------------------------------------------------------------- #


def counter_delta(points: Sequence[tuple[float, float]], *, start: float, end: float) -> tuple[float, int, bool]:
    """``(delta, resets, born_inside)`` of one counter series over ``(start, end]``.

    From raw samples, with no extrapolation (``increase()`` stretches the
    first-to-last sample difference to the full range, which over-counted
    completions by about 0.5% in every campaign 3 arm, item 47):

    - the baseline is the last sample at or before ``start``;
    - a series with no sample at or before ``start`` was born inside the
      window, and its baseline is 0: a counter that appears on its first
      increment (item 46) or a pod created mid-window starts there, and
      ``increase()`` silently loses that first value;
    - a sample lower than its predecessor is a reset (a restarted process),
      and the counter's new value is all of the increase since.

    Resolution is the scrape interval: increments after the last sample
    before ``end`` are not seen, and a series whose baseline is older than
    the fetched lookback is treated as born inside.
    """
    before = [v for t, v in points if t <= start]
    inside = [v for t, v in points if start < t <= end]
    born_inside = not before
    previous = before[-1] if before else 0.0
    delta, resets = 0.0, 0
    for value in inside:
        if value >= previous:
            delta += value - previous
        else:
            delta += value
            resets += 1
        previous = value
    return delta, resets, born_inside


def _edges(series: Iterable[tuple[dict, Sequence[tuple[float, float]]]], *, start: float, end: float,
           key: Callable[[dict], str | None] = lambda labels: "total") -> tuple[dict[str, float], dict[str, int]]:
    """Sum :func:`counter_delta` over series, grouped by ``key(labels)``
    (``None`` drops the series). Returns ``(by_key, stats)``."""
    totals: dict[str, float] = {}
    stats = {"series": 0, "resets": 0, "born_inside": 0}
    for labels, points in series:
        group = key(labels)
        if group is None:
            continue
        delta, resets, born = counter_delta(points, start=start, end=end)
        totals[group] = totals.get(group, 0.0) + delta
        stats["series"] += 1
        stats["resets"] += resets
        stats["born_inside"] += int(born)
    return totals, stats


# --------------------------------------------------------------------------- #
# Phases from the scenario's own profile (item 33)
# --------------------------------------------------------------------------- #


def profile_phases(profile: Mapping[str, Any] | None, duration_seconds: float) -> list[dict[str, Any]]:
    """``[{name, start, end, rate_hz, stress}]`` in seconds from load start.

    Mirrors the publisher's schedule (``experiments/configs/mqtt-replay/
    smart_city.py``) for the campaign 2+ profile types, as
    ``live._campaign2_profile_mean`` does. The stress phase is the highest
    offered rate: the top staircase step(s), every burst hold, every
    duty-cycle active period. A profile with no steps (ramp, burst,
    trace replay) is one phase, ``whole``, which is then also the stress
    phase; the detail of every stress-phase metric says which it was.
    """
    duration = float(duration_seconds)
    kind = (profile or {}).get("type")
    phases: list[dict[str, Any]] = []
    try:
        if kind == "staircase":
            t = 0.0
            for i, step in enumerate(profile["steps"]):
                seconds = float(step["seconds"])
                end = duration if i == len(profile["steps"]) - 1 else min(t + seconds, duration)
                if end > t:
                    phases.append({"name": f"step{i}", "start": t, "end": end, "rate_hz": float(step["rate_hz"])})
                t += seconds
        elif kind == "burst_ramp":
            base = float(profile["base_rate_hz"])
            ramp, hold = float(profile["ramp_seconds"]), float(profile["hold_seconds"])
            first, spacing = float(profile["first_onset_seconds"]), float(profile["spacing_seconds"])
            t = 0.0
            for cycle in range(int(profile["cycles"])):
                onset = first + cycle * spacing
                if onset > t:
                    phases.append({"name": f"base{cycle}", "start": t, "end": onset, "rate_hz": base})
                phases.append({"name": f"ramp{cycle}", "start": onset, "end": onset + ramp,
                               "rate_hz": (base + float(profile["ramp_to_hz"])) / 2.0})
                phases.append({"name": f"hold{cycle}", "start": onset + ramp, "end": onset + ramp + hold,
                               "rate_hz": float(profile["hold_rate_hz"])})
                t = onset + ramp + hold
            if t < duration:
                phases.append({"name": "base_tail", "start": t, "end": duration, "rate_hz": base})
        elif kind == "duty_cycle":
            first = float(profile["first_onset_seconds"])
            active, idle = float(profile["active_seconds"]), float(profile["idle_seconds"])
            idle_rate = float(profile.get("idle_rate_hz", 0.0))
            if active <= 0 or idle < 0:
                raise ValueError("duty_cycle needs a positive active period")
            if first > 0:
                phases.append({"name": "idle_lead", "start": 0.0, "end": min(first, duration), "rate_hz": idle_rate})
            t, cycle = first, 0
            while t < duration:
                phases.append({"name": f"active{cycle}", "start": t, "end": min(t + active, duration),
                               "rate_hz": float(profile["active_rate_hz"])})
                if t + active < duration:
                    phases.append({"name": f"idle{cycle}", "start": t + active,
                                   "end": min(t + active + idle, duration), "rate_hz": idle_rate})
                t, cycle = t + active + idle, cycle + 1
    except (KeyError, TypeError, ValueError):
        phases = []
    phases = [p for p in phases if p["end"] > p["start"] and p["start"] < duration]
    for p in phases:
        p["end"] = min(p["end"], duration)
    if not phases:
        return [{"name": "whole", "start": 0.0, "end": duration, "rate_hz": None, "stress": True}]
    peak = max(p["rate_hz"] for p in phases)
    for p in phases:
        p["stress"] = p["rate_hz"] == peak
    return phases


# --------------------------------------------------------------------------- #
# Histogram quantile, as Prometheus computes it
# --------------------------------------------------------------------------- #


def histogram_quantile(q: float, buckets: Mapping[float, float]) -> float | None:
    """Prometheus's ``histogram_quantile`` over cumulative ``{le: count}``.

    Linear interpolation inside the bucket the rank falls in, lower bound 0
    for the first bucket, and the highest finite bound when the rank falls
    in ``+Inf``. ``None`` when there are no observations.
    """
    ordered = sorted(buckets.items())
    if not ordered or ordered[-1][0] != math.inf:
        return None
    total = ordered[-1][1]
    if total <= 0:
        return None
    rank = q * total
    lower_bound, lower_count = 0.0, 0.0
    for i, (bound, count) in enumerate(ordered):
        if count >= rank:
            if bound == math.inf:
                return ordered[i - 1][0] if i > 0 else None
            if i == 0 and bound <= 0:
                return bound
            width = count - lower_count
            return lower_bound + (bound - lower_bound) * ((rank - lower_count) / width if width > 0 else 1.0)
        lower_bound, lower_count = bound, count
    return None


# --------------------------------------------------------------------------- #
# Manual interventions, campaign 4 definition (item 26)
# --------------------------------------------------------------------------- #


def count_out_of_band_writes_v4(
    objects: Sequence[Mapping[str, Any]],
    *,
    window_start: float,
    window_end: float,
    automated: Sequence[str] = AUTOMATED_MANAGERS_V4,
) -> tuple[int, list[dict[str, Any]]]:
    """Writes inside the window by a field manager that is not the platform,
    excluding status-subresource writes. Returns the count and EVERY
    managedFields entry inside the window, counted or not, with the reason.

    managedFields keep one timestamp per (manager, operation, subresource),
    the latest, so two writes by one manager in a window are one entry: this
    counts writers-in-window, not writes, as campaign 2's definition did.
    """
    raw: list[dict[str, Any]] = []
    counted = 0
    for obj in objects:
        metadata = obj.get("metadata") or {}
        for entry in metadata.get("managedFields") or []:
            stamp = entry.get("time")
            if not stamp:
                continue
            try:
                t = parse_rfc3339(stamp)
            except ValueError:
                continue
            if not (int(window_start) <= t <= window_end):
                continue
            manager = str(entry.get("manager", ""))
            subresource = str(entry.get("subresource", "") or "")
            if subresource == "status":
                verdict = "excluded: status subresource"
            elif any(manager == a or manager.startswith(a + "-") for a in automated):
                verdict = "excluded: automated manager"
            else:
                verdict = "counted"
                counted += 1
            raw.append({
                "kind": obj.get("kind"), "name": metadata.get("name"), "manager": manager,
                "operation": entry.get("operation"), "subresource": subresource or None,
                "time": stamp, "verdict": verdict,
            })
    return counted, raw


# --------------------------------------------------------------------------- #
# Scaling settings in force (item 33), read at window start
# --------------------------------------------------------------------------- #


def _scrub(metadata: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in metadata.items() if not any(h in k.lower() for h in _SETTINGS_SECRET_HINTS)}


def _autoscaling_annotations(annotations: Mapping[str, Any] | None) -> dict[str, Any]:
    return {k: v for k, v in (annotations or {}).items() if k.startswith("autoscaling.knative.dev/")}


def read_scaling_settings(runner: CommandRunner, *, namespace: str, interfaces: Sequence[str], now: float) -> dict[str, Any]:
    """The Knative and KEDA scaling settings in force, from the API server.

    Called by ``run.py`` immediately before the window opens. Knative's
    settings are the Service template annotations (``target``,
    ``max-scale``, ``min-scale``, ``scale-down-delay``...), each serving
    Revision's own annotations (the EAC's warm floor is written there, never
    on the template; ADR-0034/0035) and the cluster defaults in
    ``knative-serving/config-autoscaler``. KEDA's are each ScaledObject's
    replica bounds and trigger metadata (``value``/``queueLength`` and mode).
    Keys that could hold a credential are dropped. A read that fails is
    recorded in ``errors``, never filled in.
    """
    wanted = set(interfaces)
    out: dict[str, Any] = {"read_at_epoch_seconds": now, "knative_services": {}, "revisions": {},
                           "scaled_objects": {}, "config_autoscaler": None, "errors": []}

    def get(argv: list[str]) -> Any:
        result = runner.run(argv, timeout=30.0)
        if result.returncode != 0:
            out["errors"].append(f"{' '.join(argv[:4])}: exit {result.returncode}: {result.stderr[:160]}")
            return None
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            out["errors"].append(f"{' '.join(argv[:4])}: not JSON ({exc})")
            return None

    listed = get(["kubectl", "get", "services.serving.knative.dev,revisions.serving.knative.dev,scaledobjects.keda.sh",
                  "-n", namespace, "-o", "json"])
    for item in (listed or {}).get("items", []) if isinstance(listed, Mapping) else []:
        kind = item.get("kind")
        metadata = item.get("metadata") or {}
        name = metadata.get("name", "")
        spec = item.get("spec") or {}
        if kind == "Service" and name in wanted:
            template = spec.get("template") or {}
            out["knative_services"][name] = {
                "template_annotations": _autoscaling_annotations((template.get("metadata") or {}).get("annotations")),
                "container_concurrency": (template.get("spec") or {}).get("containerConcurrency"),
                "latest_ready_revision": (item.get("status") or {}).get("latestReadyRevisionName"),
            }
        elif kind == "Revision" and (metadata.get("labels") or {}).get("serving.knative.dev/service") in wanted:
            conditions = {c.get("type"): c.get("status") for c in (item.get("status") or {}).get("conditions", [])}
            out["revisions"][name] = {
                "service": metadata["labels"]["serving.knative.dev/service"],
                "annotations": _autoscaling_annotations(metadata.get("annotations")),
                "container_concurrency": spec.get("containerConcurrency"),
                "ready": conditions.get("Ready"),
                "actual_replicas": (item.get("status") or {}).get("actualReplicas"),
            }
        elif kind == "ScaledObject":
            target = (spec.get("scaleTargetRef") or {}).get("name", "")
            if not any(target == i or target.startswith(i) for i in wanted) and name not in wanted:
                continue
            out["scaled_objects"][name] = {
                "scale_target": target,
                "min_replica_count": spec.get("minReplicaCount"),
                "max_replica_count": spec.get("maxReplicaCount"),
                "polling_interval": spec.get("pollingInterval"),
                "cooldown_period": spec.get("cooldownPeriod"),
                "advanced": spec.get("advanced"),
                "triggers": [{"type": t.get("type"), "metric_type": t.get("metricType"),
                              "metadata": _scrub(t.get("metadata") or {})} for t in spec.get("triggers", [])],
            }
    autoscaler = get(["kubectl", "get", "configmap", "config-autoscaler", "-n", "knative-serving", "-o", "json"])
    if isinstance(autoscaler, Mapping):
        out["config_autoscaler"] = {k: v for k, v in (autoscaler.get("data") or {}).items() if not k.startswith("_")}
    return out


# --------------------------------------------------------------------------- #
# Collection
# --------------------------------------------------------------------------- #


def _loaded_interface(scenario_generator: Mapping[str, Any] | None) -> str:
    # The first of several loaded interfaces (ADR-0040): the per-interface
    # campaign 4 metrics still read one loaded twin.
    from .matrix import primary_loaded_interface

    return primary_loaded_interface(scenario_generator)


# Per-loaded-interface metrics (ADR-0040: two loaded twins). The weakest of
# them is what H4 reads in campaign 4: a hybrid that keeps one twin fresh by
# starving the other must not pass.
WEAKEST_LOADED_METRICS: tuple[str, ...] = (
    "within_td_share_loaded_stress",
    "odte_ge_target_fraction_loaded_stress",
)


def interface_suffix(interface: str) -> str:
    """``ngsi-ld-city-device`` -> ``device``: a metric-name-safe short form."""
    return interface.rsplit("-", 1)[-1].replace("-", "_")


def secondary_loaded_metric_names(generator: Mapping[str, Any] | None) -> tuple[str, ...]:
    """Every record metric :func:`collect_secondary_loaded` can add for a
    scenario: ``<metric>_weakest_loaded`` for :data:`WEAKEST_LOADED_METRICS`,
    and ``<metric>__<suffix>`` for each ``*_loaded*`` campaign 4 metric of
    every loaded interface after the first. The record writer takes its
    metric names from fixed lists; these names depend on the scenario, so it
    asks for them here. Campaign 4's first launch (07/11/2026, deviation 6)
    wrote none of them: they were collected, then dropped unlisted, and plan
    v5's stress gate and both H4 criteria read the weakest one."""
    from .matrix import loaded_interfaces

    names = [f"{metric}_weakest_loaded" for metric in WEAKEST_LOADED_METRICS]
    loaded_names = [name for name in CAMPAIGN4_METRICS if "_loaded" in name]
    for interface in loaded_interfaces(generator)[1:]:
        suffix = interface_suffix(interface)
        names.extend(f"{name}__{suffix}" for name in loaded_names)
    return tuple(names)


def loaded_profiles(scenario: Any) -> list[tuple[str, Mapping[str, Any] | None]]:
    """(interface, its arrival profile) for every loaded interface, in order.
    An entry without its own profile follows the scenario's top-level one."""
    from .matrix import loaded_interfaces

    entries = ((scenario.generator or {}).get("queue") or {}).get("load_interfaces") or []
    own = {e["interface"]: e.get("arrival_rate_profile") for e in entries}
    return [(name, own.get(name) or scenario.arrival_rate_profile) for name in loaded_interfaces(scenario.generator)]


def collect_secondary_loaded(
    http: HttpClient,
    config: CollectionConfig,
    *,
    scenario: Any,
    primary_scalars: Mapping[str, Measurement],
    extras: dict[str, Any],
    window_start: float,
    window_end: float,
    load_stdout: Sequence[str],
    td_by_interface: Mapping[str, float] | None,
) -> dict[str, Measurement]:
    """The ``*_loaded*`` metrics again for every loaded interface after the
    first, named ``<metric>__<suffix>``, plus ``<metric>_weakest_loaded`` for
    :data:`WEAKEST_LOADED_METRICS` (the minimum over all loaded twins; only
    when every loaded twin's value is available, else unavailable). No
    command runner is passed, so nothing cluster-side runs twice. A
    single-loaded-interface scenario adds only the weakest metrics, equal to
    the primary's."""
    profiles = loaded_profiles(scenario)
    out: dict[str, Measurement] = {}
    per_interface: dict[str, dict[str, float | None]] = {}
    values: dict[str, list[float | None]] = {m: [] for m in WEAKEST_LOADED_METRICS}
    primary_name = profiles[0][0]
    for metric in WEAKEST_LOADED_METRICS:
        m = primary_scalars.get(metric)
        values[metric].append(m.value if m is not None else None)
    per_interface[primary_name] = {
        k: v.value for k, v in primary_scalars.items() if "_loaded" in k
    }
    for interface, profile in profiles[1:]:
        scalars, _ = collect_campaign4(
            http, config,
            window_start=window_start, window_end=window_end, load_stdout=load_stdout,
            scenario_profile=profile, scenario_duration_seconds=float(scenario.duration_seconds),
            loaded_interface=interface, td_by_interface=td_by_interface, runner=None,
        )
        suffix = interface_suffix(interface)
        per_interface[interface] = {}
        for name, m in scalars.items():
            if "_loaded" not in name:
                continue
            renamed = f"{name}__{suffix}"
            out[renamed] = Measurement(renamed, m.value, m.source, f"{m.detail} [loaded interface {interface}]")
            per_interface[interface][name] = m.value
        for metric in WEAKEST_LOADED_METRICS:
            m = scalars.get(metric)
            values[metric].append(m.value if m is not None else None)
    for metric, vals in values.items():
        name = f"{metric}_weakest_loaded"
        if vals and all(v is not None for v in vals):
            out[name] = Measurement(name, float(min(vals)), "prometheus",
                                    f"minimum of {metric} over loaded interfaces {[p[0] for p in profiles]}")
        else:
            out[name] = Measurement(name, None, "unavailable",
                                    f"{metric} unavailable for at least one loaded interface "
                                    f"{[p[0] for p in profiles]}")
    extras["per_loaded_interface"] = per_interface
    return out


def collect_campaign4(
    http: HttpClient,
    config: CollectionConfig,
    *,
    window_start: float,
    window_end: float,
    load_stdout: Sequence[str],
    scenario_profile: Mapping[str, Any] | None,
    scenario_duration_seconds: float,
    loaded_interface: str = DEFAULT_LOADED_INTERFACE,
    td_by_interface: Mapping[str, float] | None = None,
    runner: CommandRunner | None = None,
    intervention_log_count: float | None = None,
    scaling_settings: Mapping[str, Any] | None = None,
    twin_interfaces: Sequence[str] = campaign2.TWIN_INTERFACES,
    platform_namespaces: Sequence[str] = campaign2.PLATFORM_NAMESPACES,
) -> tuple[dict[str, Measurement], dict[str, Any]]:
    """Every campaign 4 metric for one run: ``(scalars, fidelity_extras)``."""
    scalars: dict[str, Measurement] = {}
    extras: dict[str, Any] = {"loaded_interface": loaded_interface}
    elapsed = max(window_end - window_start, 0.0)
    step, step_s = config.step, config.step_seconds()
    ns = config.namespace
    w = _seconds(elapsed)
    w_lookback = _seconds(elapsed + EDGE_LOOKBACK_SECONDS)
    twins = tuple(sorted(twin_interfaces))
    measured = tuple(sorted(config.odte_targets))
    td = dict(td_by_interface or {})
    sel = f'direction="{config.direction}"'
    loaded_sel = f'{sel},twin_interface="{loaded_interface}"'

    # The pod -> interface map, from the one selector.
    try:
        pod_map = _pod_map(http, ns, twins, at=window_end, window=w)
        pod_map_error = None
    except (HttpError, ValueError) as exc:
        pod_map, pod_map_error = {}, f"Prometheus query failed ({exc})"
    extras["twin_pods_in_window"] = dict(sorted(pod_map.items()))
    map_query = twin_pod_map_query(ns, twins, window=w)

    _cost(http, config, scalars, extras, start=window_start, end=window_end, loaded=loaded_interface, twins=twins)
    _churn(http, config, scalars, extras, start=window_start, end=window_end, w=w, loaded=loaded_interface,
           twins=twins, measured=measured, pod_map=pod_map, pod_map_error=pod_map_error, map_query=map_query)
    cpu_raw = _cpu(http, config, scalars, extras, start=window_start, end=window_end, w_lookback=w_lookback,
                   loaded=loaded_interface, twins=twins, platform_namespaces=platform_namespaces, pod_map=pod_map,
                   pod_map_error=pod_map_error)
    _queues(http, config, scalars, extras, start=window_start, end=window_end, loaded=loaded_interface)
    completions_edge = _completions(http, config, scalars, extras, start=window_start, end=window_end,
                                    w=w, w_lookback=w_lookback, load_stdout=load_stdout, measured=measured,
                                    loaded=loaded_interface, elapsed=elapsed)
    _eac_actions(http, config, scalars, extras, start=window_start, end=window_end, w_lookback=w_lookback)
    _phases_and_h4(http, config, scalars, extras, start=window_start, end=window_end, w_lookback=w_lookback,
                   profile=scenario_profile, duration=scenario_duration_seconds, loaded=loaded_interface,
                   loaded_sel=loaded_sel, td=td, cpu_raw=cpu_raw, pod_map=pod_map, load_stdout=load_stdout,
                   completions_edge=completions_edge)
    _series(http, config, extras, start=window_start, end=window_end, loaded=loaded_interface, twins=twins)
    _quota_and_dispatchers(http, config, scalars, extras, start=window_start, end=window_end, w=w,
                           w_lookback=w_lookback, runner=runner)
    _interventions_v4(runner, config, scalars, extras, start=window_start, end=window_end,
                      log_count=intervention_log_count)
    extras["scaling_settings_at_window_start"] = (
        dict(scaling_settings) if scaling_settings is not None
        else {"error": "not read: no command runner, or a dry run"}
    )
    extras["metric_definitions"] = {
        "manual_interventions": "campaign 2/3 definition, unchanged (counts k3s and status writes)",
        "manual_interventions_v4": "excludes k3s and status-subresource writes (item 26)",
        "cold_start_to_serving_time": "survivor-biased: pods still listed after the window (item 62)",
        "cold_start_to_ready_time_unbiased": "every twin pod created in the window, from kube-state-metrics",
        "*_raw_edges": "counter differences from raw samples at the window edges with resets (item 47)",
        "*_increase_legacy": "the increase() value the campaign 2/3 metric of that name used",
    }
    return scalars, extras


# --- cost (item 27) --------------------------------------------------------- #


_COST_QUANTITIES = (
    # (name stem, inner per-pod expression or None for presence, liveness, scale, unit)
    ("pod_seconds", None, "ksm", 1.0, "pod-seconds"),
    ("ready_pod_seconds", 'kube_pod_status_ready{{namespace="{ns}",condition="true"}}', "ksm", 1.0, "pod-seconds"),
    ("requested_cpu_core_seconds",
     'sum by (namespace, pod) (kube_pod_container_resource_requests{{namespace="{ns}",resource="cpu"}})',
     "ksm", 1.0, "core-seconds"),
    ("requested_memory_gb_seconds",
     'sum by (namespace, pod) (kube_pod_container_resource_requests{{namespace="{ns}",resource="memory"}})',
     "ksm", 1e-9, "GB-seconds"),
    ("working_set_memory_gb_seconds",
     'sum by (namespace, pod) (container_memory_working_set_bytes{{namespace="{ns}",container!=""}})',
     "cadvisor", 1e-9, "GB-seconds"),
)


def _cost(http, config, scalars, extras, *, start, end, loaded, twins) -> None:
    """Integrals over the window on the scrape-step grid: at every step where
    the source was being scraped at all (the liveness query), each
    interface's value counts for one step. A step at which the source had
    data but no twin pod existed is a measured zero (scaled to zero); a step
    at which the source had no data is not counted, and the coverage is in
    the detail. A source with no data at all is unavailable."""
    ns, step, step_s = config.namespace, config.step, config.step_seconds()
    map_query = twin_pod_map_query(ns, twins)
    liveness = {
        "ksm": f'count(kube_pod_labels{{namespace="{ns}"}})',
        "cadvisor": f'count(container_memory_working_set_bytes{{namespace="{ns}",container!=""}})',
    }
    grid = max(int(round((end - start) / step_s)) + 1, 1) if step_s > 0 else 1
    live_ts: dict[str, set[float] | None] = {}
    for source, query in liveness.items():
        try:
            live_ts[source] = {t for _l, pts in _range(http, query, start, end, step) for t, _v in pts}
        except (HttpError, ValueError):
            live_ts[source] = None
    by_interface: dict[str, dict[str, float]] = {}
    pod_seconds_by_iface: dict[str, float] | None = None
    for stem, inner, source, scale, unit in _COST_QUANTITIES:
        total_name, loaded_name = f"twin_{stem}", f"twin_{stem}_loaded"
        if inner is None:
            query = f"sum by (iface) ({map_query})"
        else:
            query = f"sum by (iface) ({inner.format(ns=ns)} * on (namespace, pod) group_left (iface) {map_query})"
        ts = live_ts.get(source)
        if not ts:
            reason = (f"{'kube-state-metrics' if source == 'ksm' else 'cAdvisor'} returned no series for namespace "
                      f"{ns!r} in the window, so absence of twin pods cannot be told from absence of data; "
                      f"query was: {query}")
            scalars[total_name] = _unavailable(total_name, reason)
            scalars[loaded_name] = _unavailable(loaded_name, reason)
            continue
        try:
            series = _range(http, query, start, end, step)
        except (HttpError, ValueError) as exc:
            reason = f"Prometheus query failed ({exc}); query was: {query}"
            scalars[total_name] = _unavailable(total_name, reason)
            scalars[loaded_name] = _unavailable(loaded_name, reason)
            continue
        integral: dict[str, float] = {i: 0.0 for i in twins}
        for labels, points in series:
            iface = labels.get("iface")
            if iface not in integral:
                continue
            integral[iface] += sum(v for t, v in points if t in ts) * step_s * scale
        if inner is None:
            pod_seconds_by_iface = integral
        elif pod_seconds_by_iface and not series and sum(pod_seconds_by_iface.values()) > 0:
            reason = (f"twin pods existed but no {stem} series matched them (requests not declared, or the "
                      f"metric not exported); query was: {query}")
            scalars[total_name] = _unavailable(total_name, reason)
            scalars[loaded_name] = _unavailable(loaded_name, reason)
            continue
        for iface, value in integral.items():
            by_interface.setdefault(iface, {})[stem] = round(value, 3)
        detail = (f"{unit}, integrated on the {config.step} step grid over {len(ts)} of {grid} step(s) at which "
                  f"{source} had data; pods attributed by the one twin-pod selector (both forms, queue-proxy "
                  f"included, dispatchers excluded): {query}")
        scalars[total_name] = Measurement(total_name, round(sum(integral.values()), 3), "prometheus",
                                          f"sum over {list(twins)}; {detail}")
        scalars[loaded_name] = Measurement(loaded_name, round(integral.get(loaded, 0.0), 3), "prometheus",
                                           f"{loaded} only; {detail}")
    extras["cost_by_interface"] = by_interface


# --- churn and cold starts (item 62) -------------------------------------- #


def _churn(http, config, scalars, extras, *, start, end, w, loaded, twins, measured, pod_map, pod_map_error,
           map_query) -> None:
    ns = config.namespace
    created_query = f'max_over_time(kube_pod_created{{namespace="{ns}"}}[{w}])'
    ready_query = f'kube_pod_status_ready{{namespace="{ns}",condition="true"}}[{w}]'
    names = ("pod_starts", "pod_starts_loaded", "cold_start_to_ready_time_unbiased", "pod_starts_never_ready")
    try:
        if pod_map_error:
            raise ValueError(pod_map_error)
        created = {labels.get("pod"): points[-1][1] for labels, points in _instant(http, created_query, end) if points}
        ready_raw = {labels.get("pod"): points for labels, points in _instant(http, ready_query, end)}
    except (HttpError, ValueError) as exc:
        for name in names:
            scalars[name] = _unavailable(name, f"Prometheus query failed ({exc}); queries: {map_query} ; {created_query}")
        return
    if not created:
        reason = f"kube_pod_created returned nothing for namespace {ns!r}: kube-state-metrics not scraped or not exporting it; query was: {created_query}"
        for name in names:
            scalars[name] = _unavailable(name, reason)
        return
    starts: dict[str, int] = {i: 0 for i in twins}
    delays: list[float] = []
    never_ready = 0
    per_pod: list[dict[str, Any]] = []
    for pod, iface in sorted(pod_map.items()):
        t_created = created.get(pod)
        if t_created is None or not (int(start) <= t_created <= end):
            continue
        starts[iface] = starts.get(iface, 0) + 1
        first_ready = next((t for t, v in ready_raw.get(pod, []) if v >= 1.0 and t >= t_created), None)
        per_pod.append({"pod": pod, "interface": iface, "created": t_created, "first_ready_sample": first_ready})
        if iface not in measured:
            continue
        if first_ready is None:
            never_ready += 1
        else:
            delays.append(first_ready - t_created)
    extras["pod_starts_by_interface"] = starts
    extras["pod_starts_detail"] = per_pod
    detail = (f"twin pods whose kube_pod_created lies in the window, from raw samples (pods created AND removed "
              f"inside the window are counted, unlike a post-window listing); selector: {map_query}")
    scalars["pod_starts"] = Measurement("pod_starts", float(sum(starts.values())), "prometheus",
                                        f"sum over {list(twins)}; {detail}")
    scalars["pod_starts_loaded"] = Measurement("pod_starts_loaded", float(starts.get(loaded, 0)), "prometheus",
                                               f"{loaded} only; {detail}")
    scalars["pod_starts_never_ready"] = Measurement(
        "pod_starts_never_ready", float(never_ready), "prometheus",
        f"pods of {list(measured)} created in the window with no Ready=true sample before the window closed; {detail}")
    if delays:
        values = sorted(delays)
        mid = len(values) // 2
        median = values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2.0
        scalars["cold_start_to_ready_time_unbiased"] = Measurement(
            "cold_start_to_ready_time_unbiased", round(median, 3), "prometheus",
            f"median of {len(values)} pod(s) of {list(measured)} created in the window, kube_pod_created to the "
            f"first kube_pod_status_ready{{condition=\"true\"}} sample; an upper bound by up to one "
            f"kube-state-metrics scrape interval; pods never ready are counted in pod_starts_never_ready, not here")
    else:
        scalars["cold_start_to_ready_time_unbiased"] = _unavailable(
            "cold_start_to_ready_time_unbiased",
            f"no pod of {list(measured)} was created in the window and became ready in it; {detail}")


# --- CPU: components, raw edges, per interface (items 32, 47, 64) --------- #


def _cpu(http, config, scalars, extras, *, start, end, w_lookback, loaded, twins, platform_namespaces, pod_map,
         pod_map_error) -> dict[str, Any] | None:
    ns = config.namespace
    sut_query = f'container_cpu_usage_seconds_total{{namespace="{ns}",container!=""}}[{w_lookback}]'
    all_ns = tuple(dict.fromkeys((*platform_namespaces, *EXTRA_PLATFORM_NAMESPACES)))
    plat_query = (f'container_cpu_usage_seconds_total{{namespace=~"{"|".join(all_ns)}",container!=""}}'
                  f"[{w_lookback}]")
    names = ("twin_pod_cpu_seconds_raw_edges", "twin_cpu_seconds_raw_edges", "rabbitmq_cpu_seconds",
             "event_store_cpu_seconds", "twin_cpu_seconds_with_broker_raw_edges", "twin_cpu_seconds_loaded_raw_edges")
    try:
        sut = _instant(http, sut_query, end)
        plat = _instant(http, plat_query, end)
    except (HttpError, ValueError) as exc:
        for name in names:
            scalars[name] = _unavailable(name, f"Prometheus query failed ({exc}); queries: {sut_query} ; {plat_query}")
        return None
    if not sut:
        for name in names:
            scalars[name] = _unavailable(name, f"no cAdvisor CPU series for namespace {ns!r}; query was: {sut_query}")
        return None

    # Campaign 2's twin_pod_cpu_seconds selector, by pod name, reproduced exactly.
    legacy = re.compile(f"({'|'.join(sorted(twins))})-.*|eac-.*|forecaster-.*")
    legacy_totals, legacy_stats = _edges(sut, start=start, end=end,
                                         key=lambda l: "total" if legacy.fullmatch(l.get("pod", "")) else None)
    twin_pods = legacy_totals.get("total", 0.0)
    scalars["twin_pod_cpu_seconds_raw_edges"] = Measurement(
        "twin_pod_cpu_seconds_raw_edges", round(twin_pods, 3), "prometheus",
        f"twin_pod_cpu_seconds's own pod-name selector, from raw samples at the window edges with resets "
        f"({legacy_stats}): {sut_query}")

    component_totals: dict[str, float] = {}
    for component, pattern in SUT_NAMESPACE_COMPONENTS.items():
        rx = re.compile(pattern)
        totals, _ = _edges(sut, start=start, end=end, key=lambda l, rx=rx: "c" if rx.fullmatch(l.get("pod", "")) else None)
        if "c" in totals:
            component_totals[component] = round(totals["c"], 3)
    ns_totals, _ = _edges(plat, start=start, end=end, key=lambda l: l.get("namespace", "?"))
    breakdown = {**{f"ns:{k}": round(v, 3) for k, v in sorted(ns_totals.items())},
                 **{f"{ns}:{k}": v for k, v in component_totals.items()}}
    extras["platform_cpu_seconds_by_component"] = breakdown
    for name, component in (("rabbitmq_cpu_seconds", "rabbitmq"), ("event_store_cpu_seconds", "event_store")):
        if component in component_totals:
            scalars[name] = Measurement(name, component_totals[component], "prometheus",
                                        f"pods matching {SUT_NAMESPACE_COMPONENTS[component]!r} in {ns}, raw edges: {sut_query}")
        else:
            scalars[name] = _unavailable(name, f"no CPU series for pods matching "
                                               f"{SUT_NAMESPACE_COMPONENTS[component]!r} in {ns}; query was: {sut_query}")

    if "knative-serving" in ns_totals:
        platform = sum(v for k, v in ns_totals.items() if k in platform_namespaces)
        total = twin_pods + platform
        scalars["twin_cpu_seconds_raw_edges"] = Measurement(
            "twin_cpu_seconds_raw_edges", round(total, 3), "prometheus",
            f"twin_cpu_seconds's composition (twin pods by name + {list(platform_namespaces)}), raw edges")
        if "rabbitmq" in component_totals:
            broker = component_totals["rabbitmq"] + sum(ns_totals.get(n, 0.0) for n in EXTRA_PLATFORM_NAMESPACES)
            scalars["twin_cpu_seconds_with_broker_raw_edges"] = Measurement(
                "twin_cpu_seconds_with_broker_raw_edges", round(total + broker, 3), "prometheus",
                f"twin_cpu_seconds_raw_edges + RabbitMQ server pods + {list(EXTRA_PLATFORM_NAMESPACES)} "
                f"(KEDA polls RabbitMQ's management API, item 32)")
        else:
            scalars["twin_cpu_seconds_with_broker_raw_edges"] = _unavailable(
                "twin_cpu_seconds_with_broker_raw_edges", "no RabbitMQ server CPU series")
    else:
        reason = f"no knative-serving CPU series, so the platform share is missing; query was: {plat_query}"
        scalars["twin_cpu_seconds_raw_edges"] = _unavailable("twin_cpu_seconds_raw_edges", reason)
        scalars["twin_cpu_seconds_with_broker_raw_edges"] = _unavailable("twin_cpu_seconds_with_broker_raw_edges", reason)

    if pod_map_error:
        scalars["twin_cpu_seconds_loaded_raw_edges"] = _unavailable("twin_cpu_seconds_loaded_raw_edges", pod_map_error)
        return {"series": sut, "pod_map_ok": False}
    by_iface, _ = _edges(sut, start=start, end=end, key=lambda l: pod_map.get(l.get("pod", "")))
    extras["twin_cpu_seconds_by_interface_raw_edges"] = {k: round(v, 3) for k, v in sorted(by_iface.items())}
    scalars["twin_cpu_seconds_loaded_raw_edges"] = Measurement(
        "twin_cpu_seconds_loaded_raw_edges", round(by_iface.get(loaded, 0.0), 3), "prometheus",
        f"CPU of {loaded}'s pods, both forms, queue-proxy included, by the one twin-pod selector; raw edges")
    return {"series": sut, "pod_map_ok": True}


# --- queues (item 31) ------------------------------------------------------- #


def _queues(http, config, scalars, extras, *, start, end, loaded) -> None:
    prefix = f"ktwin.{loaded}."
    out: dict[str, Any] = {}
    for kind, metric in (("ready", "rabbitmq_detailed_queue_messages_ready"),
                         ("unacked", "rabbitmq_detailed_queue_messages_unacked")):
        query = f'max by (queue) ({metric}{{vhost="/"}})'
        name = f"loaded_queue_{kind}_max"
        try:
            series = _range(http, query, start, end, config.step)
        except (HttpError, ValueError) as exc:
            out[kind] = {"error": f"Prometheus query failed ({exc}); query was: {query}"}
            scalars[name] = _unavailable(name, out[kind]["error"])
            continue
        out[kind] = {labels.get("queue", "?"): [[t, v] for t, v in points] for labels, points in series}
        loaded_values = [v for labels, points in series if labels.get("queue", "").startswith(prefix) for _t, v in points]
        scalars[name] = (
            Measurement(name, float(max(loaded_values)), "prometheus",
                        f"max {kind} messages over the window in queue(s) {prefix}*: {query}")
            if loaded_values else
            _unavailable(name, f"no {metric} series for a queue named {prefix}*; query was: {query}"))
    extras["queue_series"] = out


# --- completions (item 47) ------------------------------------------------- #


def _completions(http, config, scalars, extras, *, start, end, w, w_lookback, load_stdout, measured, loaded,
                 elapsed) -> dict[str, float] | None:
    sel = f'direction="{config.direction}"'
    legacy_query = f"sum(increase(ktwin_observation_seconds_count{{{sel}}}[{w}]))"
    try:
        legacy = campaign2._scalar(http, legacy_query, end, config.step)
    except (HttpError, ValueError):
        legacy = None
    scalars["completions_increase_legacy"] = (
        Measurement("completions_increase_legacy", round(legacy, 3), "prometheus",
                    f"the extrapolated count processed_rate_hz and completion_ratio use: {legacy_query}")
        if legacy is not None else _unavailable("completions_increase_legacy", f"no data; query was: {legacy_query}"))

    raw_query = f"ktwin_observation_seconds_count{{{sel}}}[{w_lookback}]"
    names = ("completions_raw_edges", "completions_loaded_raw_edges", "processed_rate_hz_raw_edges",
             "completion_ratio_raw_edges")
    try:
        series = _instant(http, raw_query, end)
    except (HttpError, ValueError) as exc:
        for name in names:
            scalars[name] = _unavailable(name, f"Prometheus query failed ({exc}); query was: {raw_query}")
        return None
    if not series:
        for name in names:
            scalars[name] = _unavailable(name, f"no ktwin_observation_seconds_count series; query was: {raw_query}")
        return None
    by_iface, stats = _edges(series, start=start, end=end, key=lambda l: l.get("twin_interface", "?"))
    total = sum(by_iface.values())
    detail = f"raw samples at the window edges, resets handled, series born inside start at 0 ({stats}): {raw_query}"
    extras["completions_by_interface_raw_edges"] = {k: round(v, 3) for k, v in sorted(by_iface.items())}
    scalars["completions_raw_edges"] = Measurement("completions_raw_edges", round(total, 3), "prometheus", detail)
    scalars["completions_loaded_raw_edges"] = Measurement(
        "completions_loaded_raw_edges", round(by_iface.get(loaded, 0.0), 3), "prometheus", f"{loaded} only; {detail}")
    scalars["processed_rate_hz_raw_edges"] = (
        Measurement("processed_rate_hz_raw_edges", round(total / elapsed, 6), "prometheus",
                    f"completions_raw_edges / {elapsed:.1f}s")
        if elapsed > 0 else _unavailable("processed_rate_hz_raw_edges", "zero-length window"))
    published = campaign2.parse_published(load_stdout)
    published_measured = sum(published.get(i, 0) for i in measured)
    measured_completions = sum(v for k, v in by_iface.items() if k in measured)
    scalars["completion_ratio_raw_edges"] = (
        Measurement("completion_ratio_raw_edges", round(measured_completions / published_measured, 6),
                    "prometheus+publisher",
                    f"{measured_completions:.0f} completions of {list(measured)} (raw edges) / {published_measured} "
                    f"published (PUBLISHED lines)")
        if published_measured > 0 else
        _unavailable("completion_ratio_raw_edges", "no PUBLISHED lines for the measured interfaces"))
    return by_iface


# --- EAC actions (items 46, 47) -------------------------------------------- #


def _eac_actions(http, config, scalars, extras, *, start, end, w_lookback) -> None:
    query = f"eac_actions_total[{w_lookback}]"
    try:
        series = _instant(http, query, end)
    except (HttpError, ValueError) as exc:
        scalars["eac_actions_raw_edges"] = _unavailable("eac_actions_raw_edges", f"Prometheus query failed ({exc})")
        return
    if not series:
        scalars["eac_actions_raw_edges"] = _unavailable(
            "eac_actions_raw_edges", f"no eac_actions_total series: this arm runs no EAC; query was: {query}")
        return
    by_kind, stats = _edges(series, start=start, end=end, key=lambda l: l.get("kind", "?"))
    extras["eac_actions_by_kind_raw_edges"] = {k: round(v, 3) for k, v in sorted(by_kind.items())}
    acted = sum(v for k, v in by_kind.items() if k != "NoAction")
    scalars["eac_actions_raw_edges"] = Measurement(
        "eac_actions_raw_edges", float(round(acted)), "prometheus",
        f"actions other than NoAction from raw samples; a kind whose series first appears inside the window "
        f"counts from 0, which increase() missed (item 46) ({stats}): {query}")


# --- phases and the loaded-interface H4 metrics (items 28, 33, 48) --------- #


def _phases_and_h4(http, config, scalars, extras, *, start, end, w_lookback, profile, duration, loaded, loaded_sel,
                   td, cpu_raw, pod_map, load_stdout, completions_edge) -> None:
    phases = profile_phases(profile, duration)
    windows = []
    for p in phases:
        a, b = start + p["start"], min(start + p["end"], end)
        if b > a:
            windows.append({**p, "abs_start": a, "abs_end": b})
    extras["phase_definition"] = [{k: p[k] for k in ("name", "start", "end", "rate_hz", "stress")} for p in phases]
    stress = [p for p in windows if p["stress"]]
    stress_label = ", ".join(p["name"] for p in stress) or "none"

    target = config.odte_targets.get(loaded)
    odte_query = f"ktwin_odte{{{loaded_sel}}}"
    try:
        odte = _range(http, odte_query, start, end, config.step)
        odte_error = None
    except (HttpError, ValueError) as exc:
        odte, odte_error = [], f"Prometheus query failed ({exc}); query was: {odte_query}"

    bucket_selector = f"ktwin_observation_seconds_bucket{{{loaded_sel}}}"
    td_value = td.get(loaded)
    le = format_bucket_bound(float(td_value)) if td_value is not None else None
    raw_td = raw_count = None
    raw_error = None
    if le is not None:
        try:
            raw_td = _instant(http, f'ktwin_observation_seconds_bucket{{{loaded_sel},le="{le}"}}[{w_lookback}]', end)
            raw_count = _instant(http, f"ktwin_observation_seconds_count{{{loaded_sel}}}[{w_lookback}]", end)
        except (HttpError, ValueError) as exc:
            raw_error = f"Prometheus query failed ({exc})"

    def by_le(a: float, b: float) -> dict[float, float] | None:
        query = f"sum by (le) (increase({bucket_selector}[{_seconds(b - a)}]))"
        try:
            series = _range(http, query, b, b, config.step)
        except (HttpError, ValueError):
            return None
        out = {}
        for labels, points in series:
            try:
                bound = float(labels.get("le", "nan"))
            except ValueError:
                continue
            if points and not math.isnan(bound):
                out[bound] = points[-1][1]
        return out or None

    loaded_pods = {p for p, i in pod_map.items() if i == loaded}
    phase_rows = []
    stress_buckets: dict[float, float] = {}
    stress_buckets_ok = bool(stress)
    for p in windows:
        a, b = p["abs_start"], p["abs_end"]
        row: dict[str, Any] = {"name": p["name"], "start": a, "end": b, "rate_hz": p["rate_hz"], "stress": p["stress"]}
        buckets = by_le(a, b)
        for q, key in ((0.5, "p50"), (0.95, "p95"), (0.99, "p99")):
            value = histogram_quantile(q, buckets) if buckets else None
            row[f"e2e_latency_ms_{key}_loaded"] = round(value * 1000.0, 3) if value is not None else None
        if p["stress"]:
            if buckets:
                for bound, count in buckets.items():
                    stress_buckets[bound] = stress_buckets.get(bound, 0.0) + count
            else:
                stress_buckets_ok = False
        samples = [v for _l, pts in odte for t, v in pts if a <= t <= b]
        row["odte_ge_target_fraction_loaded"] = (
            round(sum(1 for v in samples if v >= target) / len(samples), 6) if samples and target is not None else None)
        if cpu_raw and cpu_raw.get("pod_map_ok"):
            totals, _ = _edges(cpu_raw["series"], start=a, end=b,
                               key=lambda l: "c" if l.get("pod", "") in loaded_pods else None)
            row["twin_cpu_seconds_loaded"] = round(totals.get("c", 0.0), 3)
        else:
            row["twin_cpu_seconds_loaded"] = None
        if raw_td is not None and raw_count is not None:
            within, _ = _edges(raw_td, start=a, end=b)
            count, _ = _edges(raw_count, start=a, end=b)
            row["completions_loaded"] = round(count.get("total", 0.0), 3)
            row["within_td_share_loaded"] = (
                round(within.get("total", 0.0) / count["total"], 6) if count.get("total") else None)
        phase_rows.append(row)
    extras["phases"] = phase_rows

    # e2e quantiles over the stress phase, loaded interface.
    for q, key in ((0.5, "p50"), (0.95, "p95"), (0.99, "p99")):
        name = f"e2e_latency_ms_{key}_loaded_stress"
        value = histogram_quantile(q, stress_buckets) if stress_buckets_ok and stress_buckets else None
        scalars[name] = (
            Measurement(name, round(value * 1000.0, 3), "prometheus",
                        f"{loaded}, stress phase ({stress_label}); sum by (le) of increase() per stress segment, "
                        f"then Prometheus's interpolation: {bucket_selector}")
            if value is not None else
            _unavailable(name, f"no completions of {loaded} in the stress phase ({stress_label}); {bucket_selector}"))

    # H4 on the loaded interface (item 28).
    name, weakest_name = "odte_ge_target_fraction_loaded_stress", "odte_ge_target_fraction_loaded_stress_weakest_instance"
    if target is None:
        reason = f"no ODTE target configured for the loaded interface {loaded}"
        scalars[name], scalars[weakest_name] = _unavailable(name, reason), _unavailable(weakest_name, reason)
    elif odte_error:
        scalars[name], scalars[weakest_name] = _unavailable(name, odte_error), _unavailable(weakest_name, odte_error)
    else:
        per_instance: dict[str, list[float]] = {}
        for labels, pts in odte:
            values = [v for t, v in pts if any(p["abs_start"] <= t <= p["abs_end"] for p in stress)]
            if values:
                per_instance.setdefault(labels.get("twin_instance", "?"), []).extend(values)
        pooled = [v for vs in per_instance.values() for v in vs]
        if not pooled:
            reason = f"no ktwin_odte samples of {loaded} in the stress phase ({stress_label}); query was: {odte_query}"
            scalars[name], scalars[weakest_name] = _unavailable(name, reason), _unavailable(weakest_name, reason)
        else:
            shared = (f"stress phase ({stress_label}) against target {target}; fraction of {config.step} samples. "
                      f"ktwin_odte is a 300 s sliding window, so it lags the phase boundaries by up to one window")
            scalars[name] = Measurement(name, round(sum(1 for v in pooled if v >= target) / len(pooled), 6),
                                        "prometheus", f"{loaded}, instances pooled; {shared}: {odte_query}")
            fractions = {k: sum(1 for v in vs if v >= target) / len(vs) for k, vs in per_instance.items()}
            worst = min(fractions, key=fractions.get)
            scalars[weakest_name] = Measurement(weakest_name, round(fractions[worst], 6), "prometheus",
                                                f"weakest instance {worst!r} of {len(fractions)}; {shared}")

    # Share of the loaded interface's events completed within T_d (item 48).
    share_name, published_name = "within_td_share_loaded_stress", "within_td_per_published_loaded"
    if le is None:
        reason = (f"no T_d known for {loaded}: the harness reads it from the arm's collector-config.json and none "
                  f"was supplied")
        scalars[share_name], scalars[published_name] = _unavailable(share_name, reason), _unavailable(published_name, reason)
        return
    if raw_error or raw_td is None or raw_count is None or not raw_count:
        reason = raw_error or f"no ktwin_observation_seconds series for {loaded}"
        scalars[share_name], scalars[published_name] = _unavailable(share_name, reason), _unavailable(published_name, reason)
        return
    within_stress = sum(_edges(raw_td, start=p["abs_start"], end=p["abs_end"])[0].get("total", 0.0) for p in stress)
    count_stress = sum(_edges(raw_count, start=p["abs_start"], end=p["abs_end"])[0].get("total", 0.0) for p in stress)
    scalars[share_name] = (
        Measurement(share_name, round(within_stress / count_stress, 6), "prometheus",
                    f"{within_stress:.0f} of {count_stress:.0f} completions of {loaded} in the stress phase "
                    f"({stress_label}) at or under T_d={le}s (le bucket), raw edges; the complement is the "
                    f"SLO-violation rate among COMPLETED events")
        if count_stress > 0 else
        _unavailable(share_name, f"no completions of {loaded} in the stress phase ({stress_label})"))
    within_window, _ = _edges(raw_td, start=start, end=end)
    published = campaign2.parse_published(load_stdout).get(loaded)
    scalars[published_name] = (
        Measurement(published_name, round(within_window.get("total", 0.0) / published, 6), "prometheus+publisher",
                    f"completions of {loaded} within T_d={le}s over the window (raw edges) / {published} published "
                    f"(PUBLISHED line): an event lost or still queued counts against it, which ODTE's reliability "
                    f"term cannot see at this rate (item 48). Completions include the lead-in's tail")
        if published else
        _unavailable(published_name, f"no PUBLISHED line for {loaded} in the load output"))


# --- per-run series (item 33) ---------------------------------------------- #


def _series(http, config, extras, *, start, end, loaded, twins) -> None:
    ns, names = config.namespace, "|".join(sorted(twins))
    loaded_queue = f'queue=~"ktwin\\\\.{_regex_escape_promql(loaded)}\\\\..*"'
    loaded_sel = f'direction="{config.direction}",twin_interface="{loaded}"'
    deployments = f'namespace="{ns}",deployment=~"({names})(-.*)?",deployment!~".*dispatcher.*"'
    queries = {
        "desired_replicas_by_deployment": f"sum by (deployment) (kube_deployment_spec_replicas{{{deployments}}})",
        "ready_replicas_by_deployment": f"sum by (deployment) (kube_deployment_status_replicas_ready{{{deployments}}})",
        "knative_pods_by_interface": (f'count by (label_serving_knative_dev_service) (kube_pod_labels{{namespace="{ns}",'
                                      f'label_serving_knative_dev_service=~"{names}"}})'),
        "microservice_pods_by_interface": (f'count by (label_ktwin_twin_interface) (kube_pod_labels{{namespace="{ns}",'
                                           f'label_ktwin_twin_interface=~"{names}",pod!~".*-dispatcher-.*"}})'),
        "eac_target_replicas": "max by (interface) (eac_target_replicas)",
        "eac_warm_floor": "max by (interface) (eac_warm_floor)",
        "eac_execution_mode": 'max by (interface) (eac_execution_mode{mode="microservice"})',
        "loaded_queue_ready": f"max(rabbitmq_detailed_queue_messages_ready{{{loaded_queue}}})",
        "loaded_queue_unacked": f"max(rabbitmq_detailed_queue_messages_unacked{{{loaded_queue}}})",
        "completion_rate_hz_loaded": f"sum(rate(ktwin_observation_seconds_count{{{loaded_sel}}}[1m]))",
        "e2e_latency_ms_p95_loaded": (f"histogram_quantile(0.95, sum by (le) "
                                      f"(rate(ktwin_observation_seconds_bucket{{{loaded_sel}}}[1m]))) * 1000"),
    }
    out: dict[str, Any] = {"step": config.step, "start": start, "end": end}
    for key, query in queries.items():
        try:
            out[key] = {"query": query, "series": [
                {"metric": labels, "values": [[t, v] for t, v in points]}
                for labels, points in _range(http, query, start, end, config.step)]}
        except (HttpError, ValueError) as exc:
            out[key] = {"query": query, "error": f"Prometheus query failed ({exc})"}
    extras["series"] = out


# --- quota and dispatcher revisions --------------------------------------- #


def _quota_and_dispatchers(http, config, scalars, extras, *, start, end, w, w_lookback, runner) -> None:
    ns, step_s = config.namespace, config.step_seconds()
    quota_query = f'kube_resourcequota{{namespace="{ns}"}}'
    try:
        quota = _range(http, quota_query, start, end, config.step)
        quota_error = None
    except (HttpError, ValueError) as exc:
        quota, quota_error = [], f"Prometheus query failed ({exc}); query was: {quota_query}"
    table: dict[tuple[str, str], dict[str, dict[float, float]]] = {}
    for labels, points in quota:
        key = (labels.get("resourcequota", "?"), labels.get("resource", "?"))
        table.setdefault(key, {}).setdefault(labels.get("type", "?"), {}).update(points)
    summary, saturated_ts = {}, set()
    for (rq, resource), types in sorted(table.items()):
        used, hard = types.get("used", {}), types.get("hard", {})
        at_limit = sorted(t for t, v in used.items() if t in hard and v >= hard[t])
        saturated_ts.update(at_limit)
        summary[f"{rq}/{resource}"] = {"hard_max": max(hard.values(), default=None),
                                       "used_max": max(used.values(), default=None),
                                       "samples_at_or_over_hard": len(at_limit)}
    extras["resourcequota"] = summary if not quota_error else {"error": quota_error}
    name = "quota_saturated_seconds"
    if quota_error:
        scalars[name] = _unavailable(name, quota_error)
    elif not table:
        scalars[name] = _unavailable(name, f"no ResourceQuota in namespace {ns!r} (or kube_resourcequota not exported); "
                                           f"query was: {quota_query}")
    else:
        scalars[name] = Measurement(name, round(len(saturated_ts) * step_s, 3), "prometheus",
                                    f"{config.step} steps at which any quota resource had used >= hard: {quota_query}")

    name = "failed_create_events"
    if runner is None:
        scalars[name] = _unavailable(name, "no command runner to read Events")
    else:
        result = runner.run(["kubectl", "get", "events", "-n", ns, "--field-selector", "reason=FailedCreate",
                             "-o", "json"], timeout=30.0)
        try:
            items = json.loads(result.stdout).get("items") if result.returncode == 0 else None
        except (json.JSONDecodeError, AttributeError):
            items = None
        if not isinstance(items, list):
            scalars[name] = _unavailable(name, f"kubectl get events failed (exit {result.returncode})")
        else:
            total, raw = 0, []
            for event in items:
                stamp = event.get("lastTimestamp") or event.get("eventTime") or (event.get("metadata") or {}).get("creationTimestamp")
                try:
                    t = parse_rfc3339(stamp) if stamp else None
                except ValueError:
                    t = None
                if t is None or not (int(start) <= t <= end):
                    continue
                count = int(event.get("count") or 1)
                total += count
                raw.append({"object": (event.get("involvedObject") or {}).get("name"), "count": count,
                            "first": event.get("firstTimestamp"), "last": stamp,
                            "message": str(event.get("message", ""))[:300]})
            extras["failed_create_events"] = raw
            scalars[name] = Measurement(
                name, float(total), "kubernetes-api",
                f"sum of `count` over FailedCreate Events in {ns} whose last occurrence is in the window (an "
                f"aggregated Event that began before the window is counted whole; Events expire after the API "
                f"server's TTL, 1 h by default, so read promptly)")

    gen_query = f'kube_deployment_metadata_generation{{namespace="{ns}",deployment=~".*dispatcher.*"}}[{w_lookback}]'
    rs_query = f'max_over_time(kube_replicaset_created{{namespace="{ns}",replicaset=~".*dispatcher.*"}}[{w}])'
    try:
        generations = _instant(http, gen_query, end)
        replicasets = _instant(http, rs_query, end)
    except (HttpError, ValueError) as exc:
        for n in ("dispatcher_generation_changes", "dispatcher_replicasets_created"):
            scalars[n] = _unavailable(n, f"Prometheus query failed ({exc})")
        return
    if generations:
        changes: dict[str, int] = {}
        for labels, points in generations:
            before = [v for t, v in points if t <= start]
            previous = before[-1] if before else None
            n = 0
            for t, v in points:
                if t <= start:
                    continue
                if previous is not None and v != previous:
                    n += 1
                previous = v
            changes[labels.get("deployment", "?")] = n
        extras["dispatcher_generation_changes"] = changes
        scalars["dispatcher_generation_changes"] = Measurement(
            "dispatcher_generation_changes", float(sum(changes.values())), "prometheus",
            f"changes of metadata.generation of dispatcher Deployments inside the window (any spec change, a "
            f"rollout or a replica change): {gen_query}")
    else:
        scalars["dispatcher_generation_changes"] = _unavailable(
            "dispatcher_generation_changes", f"no kube_deployment_metadata_generation series; query was: {gen_query}")
    if replicasets:
        created = sorted(labels.get("replicaset", "?") for labels, points in replicasets
                         if points and int(start) <= points[-1][1] <= end)
        extras["dispatcher_replicasets_created"] = created
        scalars["dispatcher_replicasets_created"] = Measurement(
            "dispatcher_replicasets_created", float(len(created)), "prometheus",
            f"dispatcher ReplicaSets created inside the window (a new pod template, i.e. a rollout): {rs_query}")
    else:
        scalars["dispatcher_replicasets_created"] = _unavailable(
            "dispatcher_replicasets_created", f"no kube_replicaset_created series; query was: {rs_query}")


# --- interventions (item 26) ---------------------------------------------- #


def _interventions_v4(runner, config, scalars, extras, *, start, end, log_count) -> None:
    name = "manual_interventions_v4"
    if runner is None:
        scalars[name] = _unavailable(name, "no command runner to read managedFields")
        return
    result = runner.run(
        ["kubectl", "get", "twininterfaces,deployments,scaledobjects.keda.sh,services.serving.knative.dev",
         "-n", config.namespace, "-o", "json", "--show-managed-fields"],
        timeout=30.0,
    )
    try:
        objects = json.loads(result.stdout).get("items") if result.returncode == 0 else None
    except (json.JSONDecodeError, AttributeError):
        objects = None
    if not isinstance(objects, list):
        scalars[name] = _unavailable(name, f"kubectl managedFields read failed (exit {result.returncode})")
        return
    writes, raw = count_out_of_band_writes_v4(objects, window_start=start, window_end=end)
    extras["managed_fields_in_window"] = raw
    logged = int(log_count or 0)
    scalars[name] = Measurement(
        name, float(writes + logged), "managedFields+log",
        f"{writes} manager(s) writing inside the window outside {list(AUTOMATED_MANAGERS_V4)}, status-subresource "
        f"writes excluded, plus {logged} logged intervention(s); every entry is in fidelity.campaign4."
        f"managed_fields_in_window. The EAC is excluded only if it writes as field manager 'eac'")
