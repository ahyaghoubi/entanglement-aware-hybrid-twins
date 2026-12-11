"""The M in MAPE-K: adapters that turn HTTP APIs into a :class:`Snapshot`.

Three sources, each behind an injectable :class:`ktwin_common.httpclient.HttpClient`
(so tests run with :class:`~ktwin_common.httpclient.FakeTransport`, never a
socket):

- Prometheus (``/api/v1/query``) for ``ktwin_odte``, ``ktwin_timeliness`` and a
  queue-depth metric (docs/design.md#the-odte-metric-made-concrete).
- The RabbitMQ management API (``/api/queues/<vhost>/<queue>``) for queue
  depth and the publish rate (docs/design.md's "Feasibility notes" on KEDA's
  RabbitMQ scaler; the reactive floor the EAC must beat, evaluation.md#baselines).
- An optional forecaster service (``GET /forecast``) for the short-horizon
  arrival-rate prediction used by the burst guard.
- kube-state-metrics series, through the same Prometheus, for ADR-0039's
  "serverless exhausted" test: the serverless form's ready pods, its
  unschedulable pods, and the namespace quota's free CPU and pod count.
  The EAC reads no Kubernetes API for this; an exhaustion input that is
  unavailable stays missing and analyse.py treats it as NOT exhausted.

Every parser here tolerates the messy real world: an empty result vector, a
missing field, a non-numeric ("NaN") value, or an HTTP error. Nothing in this
module is "policy" — it only produces data for analyse.py to interpret.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import quote

from ktwin_common.httpclient import HttpClient, HttpError
from ktwin_common.logs import get_logger
from ktwin_common.timeutil import Clock

from .knowledge import ForecastState, Knowledge

__all__ = [
    "ForecastSample",
    "InterfaceObservation",
    "MetricPoint",
    "PrometheusClient",
    "PrometheusQueryError",
    "QueueSample",
    "RabbitMqClient",
    "ForecasterClient",
    "Snapshot",
    "collect_snapshot",
]

_log = get_logger(__name__)

# Label ADR-0005 uses for the primary controlled variable (PT->DT). The
# published metric is a per-direction pair (Eq. 12); this thesis controls
# ODTE_PT->DT (design.md#the-odte-metric-made-concrete). The exact label
# string is a working assumption pending the ODTE Collector's export code.
PT_TO_DT_DIRECTION = "pt_to_dt"


class PrometheusQueryError(RuntimeError):
    """The Prometheus API responded, but not with ``status: success``."""


@dataclass(frozen=True)
class MetricPoint:
    """One scalar Prometheus reading. ``value``/``timestamp`` are ``None`` when missing or NaN."""

    value: float | None
    timestamp: float | None


_MISSING_POINT = MetricPoint(value=None, timestamp=None)


@dataclass(frozen=True)
class QueueSample:
    """Parsed RabbitMQ management API ``/api/queues/<vhost>/<queue>`` response."""

    messages: int | None
    messages_ready: int | None
    messages_unacknowledged: int | None
    publish_rate: float | None

    @property
    def backlog(self) -> int | None:
        """Ready plus unacknowledged messages: the controller's queue length
        (ADR-0039 Decision 1). With Trigger parallelism 100 the dispatcher
        holds the backlog unacknowledged, so ``messages_ready`` alone stayed
        near zero through campaign 3's overloads (campaign-4-findings item 3).
        Unknown when either count is unknown, never half a sum."""
        if self.messages_ready is None or self.messages_unacknowledged is None:
            return None
        return self.messages_ready + self.messages_unacknowledged


@dataclass(frozen=True)
class ForecastSample:
    """Parsed forecaster ``GET /forecast`` response."""

    value: float | None
    lower: float | None
    upper: float | None
    horizon_seconds: float | None
    # The forecaster's own burst guard (forecaster/burst_guard.py). FOUND
    # 05/10/2026 in the campaign 2 rehearsal: while it is tripped, the
    # forecaster serves the latest observation with a zero-width band, and
    # the EAC's band check alone then always passed, so the predictive rule
    # pre-scaled on the present load as if it were a forecast.
    guard_tripped: bool = False


@dataclass(frozen=True)
class InterfaceObservation:
    """Everything monitor.py could gather for one Twin Interface this tick."""

    interface: str
    odte: MetricPoint = _MISSING_POINT
    timeliness: MetricPoint = _MISSING_POINT
    # Weakest-instance timeliness at the interface's own T_d over the
    # controller's short window (PrometheusClient.control_timeliness_by_interface):
    # the platform-side signal the switch and scale-out rules act on.
    control_timeliness: MetricPoint = _MISSING_POINT
    queue: QueueSample | None = None
    forecast: ForecastSample | None = None
    # ADR-0039 Decision 3's exhaustion inputs (kube-state-metrics via
    # Prometheus). Missing means unavailable, which is never "exhausted".
    serverless_ready_pods: MetricPoint = _MISSING_POINT
    unschedulable_pods: MetricPoint = _MISSING_POINT
    # Namespace-wide, repeated on every interface for analyse.py's convenience.
    quota_free_cpu_cores: MetricPoint = _MISSING_POINT
    quota_free_pods: MetricPoint = _MISSING_POINT


@dataclass(frozen=True)
class Snapshot:
    """One Monitor pass, timestamped by the injected :class:`Clock`."""

    collected_at: float
    interfaces: dict[str, InterfaceObservation] = field(default_factory=dict)


def _to_float(value: Any) -> float | None:
    """Best-effort numeric coercion; NaN/Inf/garbage all collapse to ``None``."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number):
        return None
    return number


class PrometheusClient:
    """Thin wrapper over the Prometheus HTTP API's instant-query endpoint.

    ``namespace`` scopes the kube-state-metrics queries to the twins'
    namespace; ``None`` leaves them unscoped.
    """

    # kube-state-metrics copies the Knative Service label onto kube_*_labels
    # under this name (--metric-labels-allowlist in
    # src/manifests/platform/kube-state-metrics/deployment.yaml).
    KNATIVE_SERVICE_LABEL = "label_serving_knative_dev_service"

    def __init__(self, http: HttpClient, namespace: str | None = None) -> None:
        self._http = http
        self._namespace = namespace

    def _sel(self, *matchers: str) -> str:
        parts = ([f'namespace="{self._namespace}"'] if self._namespace else []) + list(matchers)
        return "{" + ",".join(parts) + "}"

    def instant_query(self, promql: str) -> list[tuple[Mapping[str, str], MetricPoint]]:
        """Run an instant query, returning ``(metric labels, point)`` pairs.

        Parses the standard
        ``{"status":"success","data":{"resultType":"vector","result":[...]}}``
        shape. A malformed individual sample (missing/NaN value) yields a
        ``MetricPoint(None, None)`` rather than raising, so one bad series
        does not take down the whole reconcile.
        """
        payload = self._http.get_json("/api/v1/query", params={"query": promql})
        if not isinstance(payload, dict) or payload.get("status") != "success":
            raise PrometheusQueryError(f"query failed: {payload!r}")
        data = payload.get("data") or {}
        result = data.get("result") or []
        parsed: list[tuple[Mapping[str, str], MetricPoint]] = []
        for entry in result:
            metric = entry.get("metric", {}) if isinstance(entry, dict) else {}
            value_pair = entry.get("value") if isinstance(entry, dict) else None
            if not isinstance(value_pair, (list, tuple)) or len(value_pair) != 2:
                parsed.append((metric, _MISSING_POINT))
                continue
            ts_raw, val_raw = value_pair
            timestamp = _to_float(ts_raw)
            value = _to_float(val_raw)
            parsed.append((metric, MetricPoint(value=value, timestamp=timestamp)))
        return parsed

    def by_interface(
        self,
        promql: str,
        *,
        label: str = "twin_interface",
        reduce: Callable[[Sequence[float]], float] = min,
    ) -> dict[str, MetricPoint]:
        """Run ``promql`` and reduce the results to one point per ``label``.

        The collector exports one series per twin INSTANCE, so an interface
        usually has several. Until 04/10/2026 the last series returned won,
        which made the EAC watch one arbitrary instance (alphabetically the
        last of ten streetlights) while others sat in a sustained breach it
        never saw. ``reduce`` now picks across the numeric samples: ``min``
        by default, ADR-0008's weakest link. An interface whose every sample
        is non-numeric keeps a missing value, so analyse.py still flags it
        stale.
        """
        numeric: dict[str, list[MetricPoint]] = {}
        missing: dict[str, MetricPoint] = {}
        for metric, point in self.instant_query(promql):
            interface = metric.get(label)
            if not interface:
                continue
            if point.value is None:
                missing[interface] = point
            else:
                numeric.setdefault(interface, []).append(point)
        result = dict(missing)
        for interface, points in numeric.items():
            chosen = reduce([p.value for p in points])
            result[interface] = next(p for p in points if p.value == chosen)
        return result

    def odte_by_interface(self, direction: str = PT_TO_DT_DIRECTION) -> dict[str, MetricPoint]:
        """The weakest instance's ODTE per interface (ADR-0008)."""
        return self.by_interface(f'ktwin_odte{{direction="{direction}"}}')

    def timeliness_by_interface(self) -> dict[str, MetricPoint]:
        """The weakest instance's timeliness per interface."""
        return self.by_interface("ktwin_timeliness")

    def control_timeliness_by_interface(
        self,
        td_by_interface: Mapping[str, float],
        *,
        window_seconds: float,
        min_observations: int,
        direction: str = PT_TO_DT_DIRECTION,
    ) -> dict[str, MetricPoint]:
        """Weakest-instance timeliness per interface over a short window.

        T at each interface's OWN T_d, from the collector's histogram (the
        bucket boundary at T_d exists for exactly this, ADR-0005 §3):
        increase(bucket{le=T_d}) / increase(count) per instance, keeping only
        instances with at least ``min_observations`` in the window, then the
        minimum across them. Campaign 1 showed timeliness is what the
        platform moves and reliability is what a silent source moves
        (04/10/2026); acting on ODTE alone switched for the wrong reason.
        ``le`` is formatted as the collector renders it (repr of a float).
        """
        window = f"{int(window_seconds)}s"
        out: dict[str, MetricPoint] = {}
        for interface, td in sorted(td_by_interface.items()):
            sel = f'direction="{direction}",twin_interface="{interface}"'
            count = (
                f"sum by (twin_interface, twin_instance) "
                f"(increase(ktwin_observation_seconds_count{{{sel}}}[{window}]))"
            )
            within = (
                f"sum by (twin_interface, twin_instance) "
                f'(increase(ktwin_observation_seconds_bucket{{{sel},le="{float(td)!r}"}}[{window}]))'
            )
            promql = f"min by (twin_interface) (({within} / {count}) and ({count} >= {int(min_observations)}))"
            out.update(self.by_interface(promql))
        return out

    def queue_depth_by_interface(
        self, metric: str = "rabbitmq_queue_messages"
    ) -> dict[str, MetricPoint]:
        """Queue depth from Prometheus, as a fallback to the management API.

        The default is the series exported by RabbitMQ's own built-in
        ``rabbitmq-prometheus`` plugin, so this path depends on no metric that
        this thesis would have to invent. ``rabbitmq_queue_messages`` is ready
        plus unacknowledged, the backlog ADR-0039 Decision 1 requires (the
        default was ``rabbitmq_queue_messages_ready`` until 07/11/2026). The
        primary source of queue depth remains :class:`RabbitMqClient` (the
        management API); this exists for deployments that scrape RabbitMQ but
        do not expose its management port to the EAC. Several queues for one
        interface reduce to the deepest.
        """
        return self.by_interface(metric, reduce=max)

    # -- ADR-0039 Decision 3: is the serverless form exhausted? -------------

    def serverless_ready_pods_query(self) -> str:
        """Ready pods of each interface's serverless form, summed over its
        Knative revision Deployments (``<interface>-<rev>-deployment``, each
        labelled ``serving.knative.dev/service=<interface>``). Both series
        were already in kube-state-metrics' allowlist (campaign 2)."""
        label = self.KNATIVE_SERVICE_LABEL
        nonempty = f'{label}!=""'
        return (
            f"sum by ({label}) (kube_deployment_status_replicas_ready{self._sel()} "
            f"* on (namespace, deployment) group_left({label}) "
            f"kube_deployment_labels{self._sel(nonempty)})"
        )

    def unschedulable_pods_query(self) -> str:
        """Each interface's serverless pods the scheduler cannot place
        (``kube_pod_status_unschedulable``: PodScheduled=False, reason
        Unschedulable). The pod phase ``Pending`` is deliberately not used:
        a pod is Pending through every ordinary image pull and container
        start, so it would read every scale-up as exhaustion."""
        label = self.KNATIVE_SERVICE_LABEL
        nonempty = f'{label}!=""'
        return (
            f"sum by ({label}) (kube_pod_status_unschedulable{self._sel()} "
            f"* on (namespace, pod) group_left({label}) "
            f"kube_pod_labels{self._sel(nonempty)})"
        )

    def quota_free_query(self, resources: str) -> str:
        """Smallest headroom (hard - used) across the namespace's
        ResourceQuotas for the resources matching ``resources``.
        kube-state-metrics exports no Events, so a quota rejection cannot be
        counted directly; a quota with less headroom than one twin pod is
        the state in which the ReplicaSet controller's pod create is
        rejected, and analyse.py reads it as that."""
        hard = self._sel(f'resource=~"{resources}"', 'type="hard"')
        used = self._sel(f'resource=~"{resources}"', 'type="used"')
        return f"min by (namespace) (kube_resourcequota{hard} - ignoring(type) kube_resourcequota{used})"

    def serverless_ready_pods_by_interface(self) -> dict[str, MetricPoint]:
        return self.by_interface(self.serverless_ready_pods_query(), label=self.KNATIVE_SERVICE_LABEL, reduce=max)

    def unschedulable_pods_by_interface(self) -> dict[str, MetricPoint]:
        return self.by_interface(self.unschedulable_pods_query(), label=self.KNATIVE_SERVICE_LABEL, reduce=max)

    def namespace_scalar(self, promql: str) -> MetricPoint:
        """The smallest numeric value among results that carry a
        ``namespace`` label; missing when there is none (no quota in the
        namespace, or kube-state-metrics not scraped)."""
        points = [p for m, p in self.instant_query(promql) if m.get("namespace") and p.value is not None]
        if not points:
            return _MISSING_POINT
        return min(points, key=lambda p: p.value if p.value is not None else math.inf)

    def quota_free_cpu_cores(self) -> MetricPoint:
        return self.namespace_scalar(self.quota_free_query("requests.cpu|limits.cpu|cpu"))

    def quota_free_pods(self) -> MetricPoint:
        return self.namespace_scalar(self.quota_free_query("pods|count/pods"))


class RabbitMqClient:
    """Thin wrapper over the RabbitMQ management HTTP API."""

    # A queue name may carry this placeholder instead of the broker's UID.
    # eventing-rabbitmq names a Trigger's queue `ktwin.<trigger>.<broker-uid>`,
    # and the UID changes whenever the Broker is recreated: campaign 1's EAC
    # config carried the bring-up laptop's UID, so on the measurement machine
    # every queue it asked for did not exist (04/10/2026).
    BROKER_UID_PLACEHOLDER = "{broker_uid}"

    def __init__(self, http: HttpClient) -> None:
        self._http = http
        self._resolved: dict[tuple[str, str], str] = {}

    def resolve(self, vhost: str, queue: str) -> str | None:
        """The real name for ``queue``. A name without the placeholder is
        returned as given; one with it is matched against the vhost's queue
        list (prefix before the placeholder, suffix after) and cached. More
        than one match is ambiguous and resolves to nothing rather than to a
        guess."""
        if self.BROKER_UID_PLACEHOLDER not in queue:
            return queue
        key = (vhost, queue)
        if key not in self._resolved:
            prefix, _, suffix = queue.partition(self.BROKER_UID_PLACEHOLDER)
            listing = self._http.get_json(
                f"/api/queues/{quote(vhost, safe='')}", params={"columns": "name"}
            )
            names = [q.get("name") for q in listing if isinstance(q, dict)] if isinstance(listing, list) else []
            matches = [
                n for n in names
                if isinstance(n, str) and n.startswith(prefix) and n.endswith(suffix)
                and "." not in n[len(prefix):len(n) - len(suffix)]
            ]
            if len(matches) != 1:
                _log.warning("rabbitmq_queue_unresolved", extra={"queue": queue, "matches": matches[:5]})
                return None
            self._resolved[key] = matches[0]
        return self._resolved[key]

    def queue_stats(self, vhost: str, queue: str) -> QueueSample:
        resolved = self.resolve(vhost, queue)
        if resolved is None:
            return QueueSample(None, None, None, None)
        path = f"/api/queues/{quote(vhost, safe='')}/{quote(resolved, safe='')}"
        payload = self._http.get_json(path)
        if not isinstance(payload, dict):
            return QueueSample(None, None, None, None)
        stats = payload.get("message_stats") or {}
        publish_details = stats.get("publish_details") or {}
        return QueueSample(
            messages=_to_int(payload.get("messages")),
            messages_ready=_to_int(payload.get("messages_ready")),
            messages_unacknowledged=_to_int(payload.get("messages_unacknowledged")),
            publish_rate=_to_float(publish_details.get("rate")),
        )


class ForecasterClient:
    """Thin wrapper over the optional forecaster service.

    ``path`` defaults to ``/forecast`` -- ``forecaster.server``'s route
    returning ``{value, lower, upper, horizon_seconds, ...}``, the shape
    :meth:`forecast` parses. It is *not* ``/metrics``: that name is only the
    Prometheus text route (``/metrics-prom``) and the KEDA metrics-api route
    (``/metrics/arrival-rate``, a bare ``{"value": ...}``) on the real
    server -- neither matches what this client parses.
    """

    def __init__(self, http: HttpClient, path: str = "/forecast") -> None:
        self._http = http
        self._path = path

    def observe(self, interface: str, value: float, timestamp: float) -> None:
        """Feed one observed arrival rate (events/s into the interface's queue).

        Campaign 1's forecaster was never fed at all: it only learns through
        POST /observations and nothing posted, so /forecast had no value and
        the predictive arm could not act (04/10/2026). The EAC already reads
        each queue's publish rate from RabbitMQ every tick, so it feeds it.
        """
        from ktwin_common.timeutil import format_rfc3339

        self._http.post_json(
            "/observations", {"interface": interface, "value": value, "timestamp": format_rfc3339(timestamp)}
        )

    def forecast(self, interface: str | None = None) -> ForecastSample:
        params = {"interface": interface} if interface else None
        payload = self._http.get_json(self._path, params=params)
        if not isinstance(payload, dict):
            return ForecastSample(None, None, None, None)
        # forecaster.server's "insufficient data" fallback is the latest
        # observation, not a forecast: no forecast, so the predictive rule
        # cannot fire on it (same rehearsal finding as guard_tripped).
        if str(payload.get("model", "")).startswith("none"):
            return ForecastSample(None, None, None, _to_float(payload.get("horizon_seconds")))
        guard = payload.get("burst_guard")
        return ForecastSample(
            value=_to_float(payload.get("value")),
            lower=_to_float(payload.get("lower")),
            upper=_to_float(payload.get("upper")),
            horizon_seconds=_to_float(payload.get("horizon_seconds")),
            guard_tripped=isinstance(guard, dict) and guard.get("state") == "tripped",
        )


def _to_int(value: Any) -> int | None:
    number = _to_float(value)
    return int(number) if number is not None else None


def collect_snapshot(
    prometheus: PrometheusClient,
    rabbitmq: RabbitMqClient | None,
    forecaster: ForecasterClient | None,
    knowledge: Knowledge,
    clock: Clock,
) -> Snapshot:
    """Gather one Monitor pass across every interface in ``knowledge``.

    Each source is queried independently and failures are isolated per
    source: an HTTP error (or a malformed response) leaves that interface's
    field at its "missing" value rather than aborting the whole reconcile —
    analyse.py turns "missing" into a staleness flag, and plan.py's fail-safe
    rule holds state rather than acting on it.
    """
    collected_at = clock.now()
    try:
        odte = prometheus.odte_by_interface()
    except (HttpError, PrometheusQueryError) as exc:
        _log.warning("prometheus_odte_query_failed", extra={"error": repr(exc)})
        odte = {}
    try:
        timeliness = prometheus.timeliness_by_interface()
    except (HttpError, PrometheusQueryError) as exc:
        _log.warning("prometheus_timeliness_query_failed", extra={"error": repr(exc)})
        timeliness = {}
    try:
        control_timeliness = prometheus.control_timeliness_by_interface(
            {name: t.desired_timeliness_td for name, t in knowledge.targets.items()},
            window_seconds=knowledge.config.control_timeliness_window_seconds,
            min_observations=knowledge.config.control_min_observations,
        )
    except (HttpError, PrometheusQueryError) as exc:
        _log.warning("prometheus_control_timeliness_query_failed", extra={"error": repr(exc)})
        control_timeliness = {}

    def _exhaustion_input(read: Callable[[], Any], what: str, empty: Any) -> Any:
        try:
            return read()
        except (HttpError, PrometheusQueryError) as exc:
            _log.warning("prometheus_exhaustion_query_failed", extra={"input": what, "error": repr(exc)})
            return empty

    ready_pods = _exhaustion_input(prometheus.serverless_ready_pods_by_interface, "serverless_ready_pods", {})
    unschedulable = _exhaustion_input(prometheus.unschedulable_pods_by_interface, "unschedulable_pods", {})
    quota_cpu = _exhaustion_input(prometheus.quota_free_cpu_cores, "quota_free_cpu_cores", _MISSING_POINT)
    quota_pods = _exhaustion_input(prometheus.quota_free_pods, "quota_free_pods", _MISSING_POINT)

    interfaces: dict[str, InterfaceObservation] = {}
    for name, targets in knowledge.targets.items():
        queue: QueueSample | None = None
        if rabbitmq is not None and targets.queue_name:
            try:
                queue = rabbitmq.queue_stats(targets.queue_vhost, targets.queue_name)
            except HttpError as exc:
                _log.warning("rabbitmq_query_failed", extra={"interface": name, "error": repr(exc)})
                queue = None
        forecast: ForecastSample | None = None
        if forecaster is not None:
            try:
                forecast = forecaster.forecast(name)
            except HttpError as exc:
                _log.warning("forecast_query_failed", extra={"interface": name, "error": repr(exc)})
                forecast = None
        interfaces[name] = InterfaceObservation(
            interface=name,
            odte=odte.get(name, _MISSING_POINT),
            timeliness=timeliness.get(name, _MISSING_POINT),
            control_timeliness=control_timeliness.get(name, _MISSING_POINT),
            queue=queue,
            forecast=forecast,
            serverless_ready_pods=ready_pods.get(name, _MISSING_POINT),
            unschedulable_pods=unschedulable.get(name, _MISSING_POINT),
            quota_free_cpu_cores=quota_cpu,
            quota_free_pods=quota_pods,
        )
    return Snapshot(collected_at=collected_at, interfaces=interfaces)


def to_knowledge_forecast(sample: ForecastSample, observed_at: float) -> ForecastState:
    """Adapt a monitor.py :class:`ForecastSample` into a knowledge.py :class:`ForecastState`."""
    return ForecastState(
        value=sample.value,
        lower=sample.lower,
        upper=sample.upper,
        horizon_seconds=sample.horizon_seconds,
        observed_at=observed_at,
    )
