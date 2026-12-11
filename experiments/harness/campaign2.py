"""Campaign 2 run-record metrics (ADR-0029; docs/campaign-2-plan.md, "Interfaces
between components").

Campaign 1 measured the broker's ingress, the offered rate and a collector
that ran in parallel with the twins (04/10/2026). Everything here reads what
the twins themselves did: their completion events (via the collector's
histogram), their pods' CPU, their queues and their desired replicas. Every
metric follows ADR-0016: an input that was not measured is omitted with its
reason, never written as a number. The names carry their units.

Called from :func:`harness.live.collect_live_run_data`; standard library only.
"""

from __future__ import annotations

import json
import math
from typing import Any, Callable, Mapping, Sequence

from ktwin_common.httpclient import HttpClient, HttpError
from ktwin_common.timeutil import parse_rfc3339

from . import collect
from .live import CollectionConfig, Measurement, _unavailable
from .runner import CommandRunner

__all__ = [
    "PLATFORM_NAMESPACES",
    "TWIN_INTERFACES",
    "collect_campaign2",
    "parse_published",
    "desired_replicas_query",
    "reaction_from_replicas",
    "replicas_settled",
    "count_out_of_band_writes",
]

# Every twin on the event path, not only the measured ones: a parking spot
# event makes the parking spot twin command the off-street parking twin.
TWIN_INTERFACES: tuple[str, ...] = (
    "city-pole", "ngsi-ld-city-device", "ngsi-ld-city-offstreetparking",
    "ngsi-ld-city-parkingspot", "ngsi-ld-city-streetlight", "s4city-city-neighborhood",
)
# Where the arms' platform overheads run. Campaign 1's cost_proxy covered only
# namespace ktwin, so the Knative activator/autoscaler, Kourier and KEDA --
# the parts that differ between arms -- were invisible.
PLATFORM_NAMESPACES: tuple[str, ...] = ("knative-serving", "kourier-system", "keda", "ktwin-system")
# Field managers whose writes are the platform working, not a person.
# Configurable through ``extra_managers``; the record lists every manager it
# saw, so a name missing here shows up in the provenance, not as a silent
# false intervention.
AUTOMATED_MANAGERS: tuple[str, ...] = (
    "manager", "ktwin-operator", "eac", "keda", "keda-operator", "controller",
    "kube-controller-manager", "knative-serving", "autoscaler", "activator",
)


def _window(seconds: float) -> str:
    return f"{max(int(round(seconds)), 1)}s"


def _instant(http: HttpClient, query: str, at: float, step: str) -> list[tuple[dict, float]]:
    """One evaluation at ``at`` (a range query with start == end), finite values only."""
    result = collect.query_range(http, query, at, at, step=step)
    out = []
    for labels, points in result.series:
        if points and not (math.isnan(points[-1][1]) or math.isinf(points[-1][1])):
            out.append((labels, points[-1][1]))
    return out


def _scalar(http: HttpClient, query: str, at: float, step: str) -> float | None:
    values = _instant(http, query, at, step)
    return values[0][1] if values else None


def parse_published(load_stdout: Sequence[str]) -> dict[str, int]:
    """``PUBLISHED <interface> <count>`` lines from every load command's stdout, summed."""
    counts: dict[str, int] = {}
    for text in load_stdout:
        for line in (text or "").splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[0] == "PUBLISHED" and parts[2].isdigit():
                counts[parts[1]] = counts.get(parts[1], 0) + int(parts[2])
    return counts


# --------------------------------------------------------------------------- #
# Reaction time from desired replicas
# --------------------------------------------------------------------------- #


def reaction_from_replicas(
    points: Sequence[tuple[float, float]],
    *,
    onset: float,
    horizon_seconds: float,
    step_seconds: float,
    quiescent_samples: int = 4,
    persist_samples: int = 2,
) -> tuple[str, float | None, str]:
    """``(outcome, seconds, detail)`` with outcome ``reacted``, ``censored`` or
    ``not_assessable``.

    - Only samples at least one step after the onset count. Prometheus rounds
      sample times to the millisecond, so campaign 1 counted the sample AT
      the onset (pre-stimulus state) as a reaction at +0 s in 24 runs.
    - The count must be unchanged for ``quiescent_samples`` before the onset;
      otherwise a decay left over from the previous run would read as a
      reaction (the 04/10/2026 audit found exactly that).
    - A reaction is an increase (scale-out) that persists for
      ``persist_samples`` consecutive samples.
    - None by the horizon is censored, never the horizon as a value (ADR-0018).
    """
    before = [v for t, v in points if t < onset]
    if len(before) < quiescent_samples:
        return "not_assessable", None, f"only {len(before)} sample(s) before the onset (need {quiescent_samples})"
    baseline_window = before[-quiescent_samples:]
    if len(set(baseline_window)) != 1:
        return "not_assessable", None, f"desired replicas not quiescent before the onset: {baseline_window}"
    baseline = baseline_window[0]
    after = [(t, v) for t, v in points if t >= onset + step_seconds and t <= onset + horizon_seconds]
    for i, (t, v) in enumerate(after):
        if v > baseline:
            run = after[i:i + persist_samples]
            if len(run) == persist_samples and all(value > baseline for _, value in run):
                return "reacted", round(t - onset, 3), f"{baseline:g} -> {v:g} desired replicas at +{t - onset:.1f}s"
    return "censored", None, f"no persistent scale-out above {baseline:g} within {horizon_seconds:g}s of the onset"


# --------------------------------------------------------------------------- #
# Manual interventions from managedFields
# --------------------------------------------------------------------------- #


def count_out_of_band_writes(
    objects: Sequence[Mapping[str, Any]],
    *,
    window_start: float,
    window_end: float,
    automated: Sequence[str] = AUTOMATED_MANAGERS,
) -> tuple[int, dict[str, int]]:
    """Writes inside the window by a field manager that is not the platform.

    Returns the count and every manager seen in the window with its count, so
    the record shows what was excluded as automated. managedFields times have
    one-second resolution; a write in the second the window opens counts.
    """
    seen: dict[str, int] = {}
    out_of_band = 0
    for obj in objects:
        for entry in (obj.get("metadata") or {}).get("managedFields") or []:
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
            seen[manager] = seen.get(manager, 0) + 1
            if not any(manager == a or manager.startswith(a + "-") for a in automated):
                out_of_band += 1
    return out_of_band, seen


# --------------------------------------------------------------------------- #
# Collection
# --------------------------------------------------------------------------- #


def collect_campaign2(
    http: HttpClient,
    config: CollectionConfig,
    *,
    window_start: float,
    window_end: float,
    load_stdout: Sequence[str],
    stimulus_onset_epoch: float | None,
    reaction_horizon_seconds: float | None,
    node_cpu_seconds: float | None,
    runner: CommandRunner | None,
    intervention_log_count: float | None,
    twin_interfaces: Sequence[str] = TWIN_INTERFACES,
    platform_namespaces: Sequence[str] = PLATFORM_NAMESPACES,
) -> tuple[dict[str, Measurement], dict[str, Any]]:
    """Every campaign 2 metric for one run: ``(scalars, fidelity_extras)``."""
    scalars: dict[str, Measurement] = {}
    extras: dict[str, Any] = {}
    elapsed = max(window_end - window_start, 0.0)
    w = _window(elapsed)
    sel = f'direction="{config.direction}"'
    step = config.step
    measured = tuple(sorted(config.odte_targets))

    def attempt(name: str, query: str, fn: Callable[[float | None], Measurement]) -> None:
        try:
            value = _scalar(http, query, window_end, step)
        except (HttpError, ValueError) as exc:
            scalars[name] = _unavailable(name, f"Prometheus query failed ({exc}); query was: {query}")
            return
        scalars[name] = fn(value) if value is not None else _unavailable(
            name, f"no finite value in the window; query was: {query}"
        )

    # End-to-end latency: production to twin completion (ADR-0029).
    for quantile, key in ((0.5, "p50"), (0.95, "p95"), (0.99, "p99")):
        name = f"e2e_latency_ms_{key}"
        query = (f"histogram_quantile({quantile:g}, sum by (le) "
                 f"(increase(ktwin_observation_seconds_bucket{{{sel}}}[{w}]))) * 1000")
        attempt(name, query, lambda v, n=name, q=query: Measurement(
            n, round(v, 3), "prometheus", f"completion latency over the run window, ms: {q}"))

    completions_query = f"sum(increase(ktwin_observation_seconds_count{{{sel}}}[{w}]))"
    try:
        completions = _scalar(http, completions_query, window_end, step)
    except (HttpError, ValueError):
        completions = None
    if completions is not None and elapsed > 0:
        scalars["processed_rate_hz"] = Measurement(
            "processed_rate_hz", round(completions / elapsed, 6), "prometheus",
            f"twin completions per second over the window: {completions_query} / {elapsed:.1f}s",
        )
    else:
        scalars["processed_rate_hz"] = _unavailable(
            "processed_rate_hz", f"no completion count; query was: {completions_query}")

    published = parse_published(load_stdout)
    published_measured = sum(published.get(i, 0) for i in measured)
    if completions is not None and published_measured > 0:
        scalars["completion_ratio"] = Measurement(
            "completion_ratio", round(completions / published_measured, 6), "prometheus+publisher",
            f"{completions:.0f} completions / {published_measured} events published to {list(measured)} "
            f"(PUBLISHED lines). Completions in the window include the lead-in's tail and exclude any "
            f"backlog finished after the window, so a value slightly off 1 is expected",
        )
    else:
        scalars["completion_ratio"] = _unavailable(
            "completion_ratio",
            "no PUBLISHED lines for the measured interfaces in the load output, or no completion count",
        )

    # Twin-path CPU: the twins (both forms, queue-proxy included) and their
    # dispatchers, the EAC and forecaster, plus the platform namespaces.
    pods = "|".join(sorted(twin_interfaces))
    twin_query = (f'sum(increase(container_cpu_usage_seconds_total{{namespace="{config.namespace}",'
                  f'pod=~"({pods})-.*|eac-.*|forecaster-.*"}}[{w}]))')
    ns = "|".join(platform_namespaces)
    platform_query = f'sum by (namespace) (increase(container_cpu_usage_seconds_total{{namespace=~"{ns}"}}[{w}]))'
    try:
        twin_pods = _scalar(http, twin_query, window_end, step)
        platform = _instant(http, platform_query, window_end, step)
    except (HttpError, ValueError) as exc:
        twin_pods, platform = None, []
        extras["twin_cpu_error"] = repr(exc)
    platform_by_ns = {labels.get("namespace", "?"): value for labels, value in platform}
    extras["platform_cpu_seconds_by_namespace"] = platform_by_ns
    if twin_pods is not None:
        scalars["twin_pod_cpu_seconds"] = Measurement(
            "twin_pod_cpu_seconds", round(twin_pods, 3), "prometheus", f"twin pods only: {twin_query}")
    else:
        scalars["twin_pod_cpu_seconds"] = _unavailable("twin_pod_cpu_seconds", f"no data; query was: {twin_query}")
    if twin_pods is not None and "knative-serving" in platform_by_ns:
        total = twin_pods + sum(platform_by_ns.values())
        scalars["twin_cpu_seconds"] = Measurement(
            "twin_cpu_seconds", round(total, 3), "prometheus",
            f"twin pods + platform namespaces {sorted(platform_by_ns)}: {twin_query} + {platform_query}",
        )
        if completions:
            scalars["twin_cpu_seconds_per_event"] = Measurement(
                "twin_cpu_seconds_per_event", round(total / completions, 9), "prometheus",
                f"twin_cpu_seconds / {completions:.0f} completions",
            )
    else:
        reason = ("the platform namespaces returned no CPU series, so the overheads that differ between "
                  f"arms are missing and a partial sum would mislead; queries: {twin_query} ; {platform_query}")
        scalars["twin_cpu_seconds"] = _unavailable("twin_cpu_seconds", reason)
    if "twin_cpu_seconds_per_event" not in scalars:
        scalars["twin_cpu_seconds_per_event"] = _unavailable(
            "twin_cpu_seconds_per_event", "twin_cpu_seconds or the completion count is unavailable")
    if node_cpu_seconds is not None:
        scalars["node_cpu_seconds"] = Measurement(
            "node_cpu_seconds", round(node_cpu_seconds, 3), "cgroup",
            "CPU-seconds of the k3d node cgroups over the window (everything the cluster ran)")
    else:
        scalars["node_cpu_seconds"] = _unavailable("node_cpu_seconds", "node cgroup CPU counters not readable")

    # ODTE: the true weakest instance (campaign 1's "_weakest" pooled
    # instances within an interface, which is not ADR-0008's weakest link).
    odte_query = f"ktwin_odte{{{sel}}}"
    try:
        result = collect.query_range(http, odte_query, window_start, window_end, step=step)
        fractions = {}
        for labels, points in result.series:
            iface, inst = labels.get("twin_interface"), labels.get("twin_instance")
            target = config.odte_targets.get(iface)
            finite = [v for _t, v in points if not (math.isnan(v) or math.isinf(v))]
            if target is None or not finite:
                continue
            fractions[f"{iface}/{inst}"] = sum(1 for v in finite if v >= target) / len(finite)
        if fractions:
            worst = min(fractions, key=fractions.get)
            scalars["odte_ge_target_fraction_weakest_instance"] = Measurement(
                "odte_ge_target_fraction_weakest_instance", round(fractions[worst], 6), "prometheus",
                f"weakest instance {worst!r} of {len(fractions)}; per instance, fraction of samples at or "
                f"above its interface's target: {odte_query}",
            )
            extras["odte_fraction_by_instance"] = {k: round(v, 6) for k, v in sorted(fractions.items())}
        else:
            scalars["odte_ge_target_fraction_weakest_instance"] = _unavailable(
                "odte_ge_target_fraction_weakest_instance", f"no per-instance ODTE samples; query was: {odte_query}")
    except (HttpError, ValueError) as exc:
        scalars["odte_ge_target_fraction_weakest_instance"] = _unavailable(
            "odte_ge_target_fraction_weakest_instance", f"Prometheus query failed ({exc})")

    # Per-queue depth, as data (never a gate, ADR-0023).
    queue_query = 'max by (queue) (rabbitmq_detailed_queue_messages_ready{vhost="/"})'
    try:
        result = collect.query_range(http, queue_query, window_start, window_end, step=step)
        extras["queue_depth_max_by_queue"] = {
            labels.get("queue", "?"): max((v for _t, v in points if not math.isnan(v)), default=0.0)
            for labels, points in result.series
        }
    except (HttpError, ValueError) as exc:
        extras["queue_depth_max_by_queue"] = {"error": repr(exc)}

    _reaction(http, config, scalars, extras, onset=stimulus_onset_epoch, horizon=reaction_horizon_seconds,
              window_end=window_end, interfaces=measured)
    _interventions(runner, config, scalars, extras, window_start=window_start, window_end=window_end,
                   log_count=intervention_log_count)
    _controller_actions(http, config, scalars, extras, window_start=window_start, window_end=window_end, w=w)
    return scalars, extras


def _step_seconds(step: str) -> float:
    """A Prometheus step such as ``15s`` or ``1m`` in seconds."""
    units = {"s": 1.0, "m": 60.0, "h": 3600.0}
    if step and step[-1] in units:
        return float(step[:-1]) * units[step[-1]]
    return float(step)


def mode_transitions(points: Sequence[tuple[float, float]]) -> tuple[int, int, int]:
    """``(to_microservice, to_serverless, microservice_samples)`` from one
    interface's ``eac_execution_mode{mode="microservice"}`` series.

    The gauge is 1 while the EAC commands microservice and 0 otherwise, so a
    rise is a switch to microservice and a fall a revert. A state already
    held at the window's first sample is not a switch inside the window.
    """
    up = down = held = 0
    previous: float | None = None
    for _t, value in points:
        if math.isnan(value) or math.isinf(value):
            continue
        on = value >= 0.5
        held += int(on)
        if previous is not None:
            up += int(on and not previous)
            down += int(previous and not on)
        previous = on
    return up, down, held


def _controller_actions(http, config, scalars, extras, *, window_start, window_end, w) -> None:
    """What the EAC did inside the window (ADR-0036).

    Campaign 2's records carried no controller action counts, so "the
    controller never acted" could be shown only from the six hours
    Prometheus retained (docs/bring-up-log.md, 03/11/2026). An arm without
    an EAC has no series, and every metric here is then unavailable, never 0.
    """
    names = ("eac_switches_to_microservice", "eac_switches_to_serverless",
             "eac_microservice_seconds", "eac_actions")
    mode_query = 'max by (interface) (eac_execution_mode{mode="microservice"})'
    try:
        result = collect.query_range(http, mode_query, window_start, window_end, step=config.step)
        series = [(labels, sorted(points)) for labels, points in result.series]
    except (HttpError, ValueError) as exc:
        series, reason = [], f"Prometheus query failed ({exc}); query was: {mode_query}"
    else:
        reason = (f"no eac_execution_mode series in the window: this arm runs no EAC, or it was not "
                  f"scraped; query was: {mode_query}")
    if series:
        step = _step_seconds(config.step)
        per_interface = {}
        for labels, points in series:
            up, down, held = mode_transitions(points)
            per_interface[labels.get("interface", "?")] = {
                "to_microservice": up, "to_serverless": down, "microservice_seconds": held * step,
                "microservice_at_start": bool(points) and points[0][1] >= 0.5,
            }
        extras["eac_mode_by_interface"] = per_interface
        detail = f"summed over {sorted(per_interface)} from {mode_query} at step {config.step}"
        scalars["eac_switches_to_microservice"] = Measurement(
            "eac_switches_to_microservice", float(sum(v["to_microservice"] for v in per_interface.values())),
            "prometheus", f"rises of the commanded-mode gauge, {detail}")
        scalars["eac_switches_to_serverless"] = Measurement(
            "eac_switches_to_serverless", float(sum(v["to_serverless"] for v in per_interface.values())),
            "prometheus", f"falls of the commanded-mode gauge, {detail}")
        scalars["eac_microservice_seconds"] = Measurement(
            "eac_microservice_seconds", float(sum(v["microservice_seconds"] for v in per_interface.values())),
            "prometheus", f"interface-seconds commanded as microservice, {detail}")
    else:
        for name in names[:3]:
            scalars[name] = _unavailable(name, reason)

    actions_query = f"sum by (kind) (increase(eac_actions_total[{w}]))"
    try:
        by_kind = {labels.get("kind", "?"): value
                   for labels, value in _instant(http, actions_query, window_end, config.step)}
    except (HttpError, ValueError) as exc:
        by_kind, actions_reason = {}, f"Prometheus query failed ({exc}); query was: {actions_query}"
    else:
        actions_reason = f"no eac_actions_total series in the window; query was: {actions_query}"
    if by_kind:
        extras["eac_actions_by_kind"] = {k: round(v, 3) for k, v in sorted(by_kind.items())}
        acted = sum(v for k, v in by_kind.items() if k != "NoAction")
        scalars["eac_actions"] = Measurement(
            "eac_actions", float(round(acted)), "prometheus",
            f"actions other than NoAction (increase() extrapolates, so rounded): {actions_query}")
    else:
        scalars["eac_actions"] = _unavailable("eac_actions", actions_reason)


def desired_replicas_query(namespace: str, interfaces: Sequence[str]) -> str:
    """Summed desired replicas of the twin workloads, both forms, no dispatchers.

    The one observable for reaction time and for the pre-window settle check
    (:func:`replicas_settled`), so the settle check tests exactly what the
    quiescence rule will later read.
    """
    names = "|".join(sorted(interfaces))
    return (f'sum(kube_deployment_spec_replicas{{namespace="{namespace}",'
            f'deployment=~"({names})(-.*)?",deployment!~".*dispatcher.*"}})')


def replicas_settled(
    points: Sequence[tuple[float, float]], *, now: float, settle_seconds: float, step_seconds: float,
) -> tuple[bool, str]:
    """Whether desired replicas held one value for the last ``settle_seconds``.

    Deviation 4 (25/10/2026): a scale-up before the window -- a serverless
    form woken from zero by the lead-in, or one draining the previous arm's
    backlog -- is held by Knative's 5 m ``scale-down-delay`` and released
    inside the quiescence window, so the run's reaction time was not
    assessable. A count unchanged for longer than that delay cannot still be
    a held peak. Samples must cover the whole span: a gap is not evidence of
    stability.
    """
    span = [(t, v) for t, v in points if t >= now - settle_seconds]
    if not span or span[0][0] > now - settle_seconds + step_seconds or span[-1][0] < now - 2 * step_seconds:
        return False, f"only {len(span)} sample(s) cover the last {settle_seconds:g}s"
    values = sorted({v for _, v in span})
    if len(values) != 1:
        return False, f"desired replicas changed within the last {settle_seconds:g}s: {values}"
    return True, f"desired replicas held at {values[0]:g} for the last {settle_seconds:g}s"


def _reaction(http, config, scalars, extras, *, onset, horizon, window_end, interfaces) -> None:
    if onset is None:
        reason = "no stimulus in this scenario, so there is nothing to react to"
        scalars["reaction_time_s"] = _unavailable("reaction_time_s", reason)
        scalars["reaction_censored"] = _unavailable("reaction_censored", reason)
        return
    step_seconds = float(str(config.step).rstrip("s"))
    horizon_seconds = horizon if horizon is not None else max(window_end - onset, step_seconds)
    query = desired_replicas_query(config.namespace, interfaces)
    try:
        result = collect.query_range(http, query, onset - 6 * step_seconds, min(onset + horizon_seconds, window_end),
                                     step=config.step)
        points = [pt for _labels, series in result.series for pt in series]
    except (HttpError, ValueError) as exc:
        reason = f"Prometheus query failed ({exc}); query was: {query}"
        scalars["reaction_time_s"] = _unavailable("reaction_time_s", reason)
        scalars["reaction_censored"] = _unavailable("reaction_censored", reason)
        return
    outcome, seconds, detail = reaction_from_replicas(
        sorted(points), onset=onset, horizon_seconds=horizon_seconds, step_seconds=step_seconds)
    extras["reaction"] = {"outcome": outcome, "detail": detail, "horizon_seconds": horizon_seconds, "query": query}
    if outcome == "reacted":
        scalars["reaction_time_s"] = Measurement("reaction_time_s", seconds, "prometheus", f"{detail}: {query}")
        scalars["reaction_censored"] = Measurement("reaction_censored", 0.0, "prometheus", detail)
    elif outcome == "censored":
        scalars["reaction_time_s"] = _unavailable("reaction_time_s", f"censored: {detail}")
        scalars["reaction_censored"] = Measurement("reaction_censored", 1.0, "prometheus", detail)
    else:
        scalars["reaction_time_s"] = _unavailable("reaction_time_s", f"not assessable: {detail}")
        scalars["reaction_censored"] = _unavailable("reaction_censored", f"not assessable: {detail}")


def _interventions(runner, config, scalars, extras, *, window_start, window_end, log_count) -> None:
    name = "manual_interventions"
    if runner is None:
        scalars[name] = _unavailable(name, "no command runner to read managedFields")
        return
    result = runner.run(
        ["kubectl", "get", "twininterfaces,deployments,scaledobjects.keda.sh,services.serving.knative.dev",
         "-n", config.namespace, "-o", "json", "--show-managed-fields"],
        timeout=30.0,
    )
    try:
        objects = json.loads(result.stdout).get("items", []) if result.returncode == 0 else None
    except (json.JSONDecodeError, AttributeError):
        objects = None
    if objects is None:
        scalars[name] = _unavailable(name, f"kubectl managedFields read failed (exit {result.returncode})")
        return
    writes, seen = count_out_of_band_writes(objects, window_start=window_start, window_end=window_end)
    extras["field_managers_in_window"] = seen
    total = writes + (int(log_count) if log_count else 0)
    scalars[name] = Measurement(
        name, float(total), "managedFields+log",
        f"{writes} write(s) inside the window by a field manager outside {list(AUTOMATED_MANAGERS)}, plus "
        f"{int(log_count or 0)} logged intervention(s); managers seen: {seen}",
    )
