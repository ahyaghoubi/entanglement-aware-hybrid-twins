"""Live collection: turn one real run into the same data dictionary
``run.py``'s ``--dry-run`` path synthesises, but read from real sources.

This module is the non-dry-run half of ``run.py`` step 3. It exists as its
own module rather than as a branch inside ``run_one`` because the honest
version of "collect a run" is considerably more than a few queries: every
input has a different real source, several of them are not available on
every cluster, and **an input that was not measured must never be recorded
as a zero**.

Sources, per input (ADR-0016):

===========================  ==========================================
input                        authoritative source
===========================  ==========================================
``intended_rate_hz``         the scenario's own arrival-rate profile
``achieved_rate_hz``         k6 summary (HTTP path); Prometheus event
                             rate (queue-only scenarios)
``dropped_iterations``       k6 summary; emqtt-bench summary on the
                             queue path
``throughput_series``        Prometheus range query, event rate
``queue_depth_samples``      Prometheus range query, RabbitMQ depth summed
                             over every queue (the SUT's backlog; data)
``ingress_queue_depth_samples`` Prometheus range query, the MQTT ingress
                             queue only (what the depth monitor bounds)
``generator_cpu_fraction``   host cgroup ``generator.slice``
``sut_cpu_fraction``         host cgroups of the k3d node containers
``throttle_event_count``     sysfs core + package throttle count
                             delta, summed over every present CPU
``latency_p*_ms``            k6 summary; else the ODTE Collector's own
                             ``ktwin_observation_seconds`` histogram
``cpu_seconds``              Prometheus, container CPU over the SUT
                             namespace
``events_processed``         Prometheus, ``ktwin_observation_seconds_count``
===========================  ==========================================

**Unavailable is a first-class outcome.** Every reader returns a
:class:`Measurement` (or :class:`SeriesMeasurement`) carrying its value
*and* where the value came from. A reader that cannot read returns
``value=None`` with a ``source`` of ``"unavailable"`` and a reason. Callers
(``run.py``) then:

- omit that key from the run record's ``metrics`` object entirely, because
  ``analysis.io``'s schema admits only numbers and lists of numbers -- a
  missing metric is missing, never a fabricated ``0``; and
- let the corresponding fidelity monitor fail with ``"not measured"``, so
  the run is marked invalid with an explicit reason rather than quietly
  passing on a placeholder.

That is the same convention ``preflight.py`` already uses ("report
``skipped``, never guess") applied to measurement rather than to machine
state.

All HTTP goes through ``ktwin_common.httpclient.HttpClient`` and all file
reads through an injected ``read_text``, so every path here is drivable
from a test with no cluster (ADR-0013).
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping, Sequence

from analysis.tuning import count_hand_chosen_bounds
from ktwin_common.httpclient import HttpClient, HttpError

from . import collect
from .matrix import ScenarioDef, primary_loaded_interface
from .runner import CommandRunner

__all__ = [
    "CPU_SYSFS_ROOT",
    "DEFAULT_QUERIES",
    "CollectionConfig",
    "LiveRunData",
    "Measurement",
    "SeriesMeasurement",
    "collect_live_run_data",
    "cold_start_to_serving",
    "joules_per_event",
    "manual_interventions",
    "manual_tuning_actions",
    "odte_above_target",
    "parse_cpu_list",
    "present_cpus",
    "cgroup_is_populated",
    "generator_argv",
    "read_cgroup_set_cpu_seconds",
    "read_cgroup_set_cpus",
    "read_cpuset_cpu_count",
    "read_cpuset_cpu_seconds",
    "read_cpuset_cpus",
    "resolve_k3d_node_cgroups",
    "read_throttle_count",
    "reaction_time",
]

# The sysfs tree experiments/harness/preflight.py's
# `check_thermal_throttle_counters` reads through the same function
# (`read_throttle_count`) -- one source of truth for "did this machine
# throttle", sampled here as a before/after delta rather than as an absolute
# count. Until 26/09/2026 this was cpu0's core_throttle_count alone; on the
# measurement machine cpu0 had recorded 5281 events and cpu6 47442, so
# throttling on the other eleven CPUs was invisible to the monitor.
CPU_SYSFS_ROOT = "/sys/devices/system/cpu"

# Host cpusets set up by experiments/configs/cpuset/setup.sh. The fidelity
# monitor that uses them (`check_generator_vs_sut_cpu`) is explicitly a
# *per-cpuset* comparison (docs/evaluation.md 'Fidelity monitors'), which is
# why these are read from the host cgroup tree rather than from Prometheus:
# a container-level CPU metric cannot tell the generator's cores apart from
# the cluster's.
#
# The generator side is a persistent systemd slice with AllowedCPUs=; every
# load command is launched inside it (`generator_argv`), and the slice keeps
# the CPU time of scopes that have already exited. The SUT side is the k3d
# node containers themselves, pinned with `docker update --cpuset-cpus`:
# a running k3d cluster cannot be moved under a different cgroup parent, so
# their own docker-<id>.scope cgroups are resolved at run time
# (`resolve_k3d_node_cgroups`) and summed.
#
# Until 26/09/2026 both sides were bare cgroups (generator.cpuset,
# k3d.cpuset) that setup.sh created and nothing ever moved a process into:
# the isolation check would have passed on two disjoint CPU lists while
# nothing was isolated, and both CPU fractions would have been read from
# empty cgroups as a measured 0.0.
GENERATOR_SLICE = "generator.slice"
DEFAULT_GENERATOR_CGROUP = f"/sys/fs/cgroup/{GENERATOR_SLICE}"
DEFAULT_K3D_CLUSTER = "ktwin-thesis"
CGROUP_ROOT = "/sys/fs/cgroup"

# RAPL's cumulative package-domain energy counter, in microjoules. Root-only
# since Linux 5.10 (CVE-2020-8694), and absent entirely on Apple Silicon --
# which is why H5's Joules measure is registered as EXPLORATORY in
# docs/pre-registration.md while CPU-seconds-per-event is the primary.
DEFAULT_RAPL_PATH = "/sys/class/powercap/intel-rapl:0/energy_uj"

# PromQL templates. Placeholders are filled by `CollectionConfig.render`:
#   {ns}         the SUT namespace (Twin Interface workloads)
#   {direction}  ODTE direction, "pt_to_dt" (ADR-0008: the controlled one)
#   {window}     the run's own duration as a PromQL range, e.g. "900s"
#   {q}          a quantile in [0, 1], for the latency template only
#
# Every metric named here is one this repository or the platform genuinely
# exposes: `ktwin_observation_seconds*` is the ODTE Collector's own
# histogram (src/odte_collector/), `container_cpu_usage_seconds_total` is
# kubelet/cAdvisor and `rabbitmq_detailed_queue_messages_ready` is the
# RabbitMQ Prometheus plugin's per-object family -- see
# src/manifests/platform/prometheus/ for the scrape configuration that makes
# the latter two exist at all. A cluster without those scrape targets
# resolves those queries to empty, which this module reports as
# `unavailable`, not as zero.
#
# Every template below was run against the live cluster on 12/09/2026 and
# its result inspected, not merely written and unit-tested -- which is how
# the `queue_depth` label bug immediately below was found.
DEFAULT_QUERIES: dict[str, str] = {
    "event_rate": 'sum(rate(ktwin_observation_seconds_count{{direction="{direction}"}}[1m]))',
    "events_total": 'sum(increase(ktwin_observation_seconds_count{{direction="{direction}"}}[{window}]))',
    "latency_quantile": (
        "histogram_quantile({q}, sum by (le) "
        '(rate(ktwin_observation_seconds_bucket{{direction="{direction}"}}[1m]))) * 1000'
    ),
    # `rabbitmq_detailed_*`, not `rabbitmq_*`: RabbitMQ's aggregated
    # /metrics endpoint exposes `rabbitmq_queue_messages_ready` as a single
    # cluster-wide gauge with NO vhost or queue label, while the per-object
    # families on /metrics/detailed carry both. FOUND LIVE 12/09/2026 --
    # the first version of this query selected `vhost="/"` on the
    # aggregated series and matched nothing at all, which this module would
    # have reported (correctly, but uselessly) as "queue depth unavailable"
    # on a cluster that was in fact exporting it. Both endpoints are
    # scraped; see src/manifests/platform/prometheus/rabbitmq-servicemonitor.yaml.
    "queue_depth": 'sum(rabbitmq_detailed_queue_messages_ready{{vhost="/"}})',
    # The ingress queue alone: what the queue-depth fidelity monitor bounds
    # (ADR-0023). `queue_depth` above, summed over every queue, is the
    # system under test's own backlog -- recorded as data, never a gate.
    "ingress_queue_depth": 'sum(rabbitmq_detailed_queue_messages_ready{{vhost="/",queue="{ingress_queue}"}})',
    "sut_cpu_seconds": 'sum(increase(container_cpu_usage_seconds_total{{namespace="{ns}"}}[{window}]))',
    # NOT aggregated in PromQL: the per-series values are needed, because each
    # twin interface is compared against ITS OWN target (ADR-0005 Decision 4 --
    # a sensor reporting every 10s must stay fresher than one reporting every
    # 12 minutes). Summing or averaging here would compare a mixed population
    # against a single threshold, which is the exact error the per-twin target
    # exists to prevent.
    "odte_series": 'ktwin_odte{{direction="{direction}"}}',
    # H2's reaction time (ADR-0018): how many twin-workload pods are running.
    #
    # This is deliberately NOT `eac_execution_mode` or `eac_actions_total`,
    # which are far more precise and which the EAC already exports -- the
    # criterion compares `ours-predictive` against `keda-reactive-strongest`,
    # and the reference arm HAS NO EAC (src/manifests/overlays/apply.sh
    # removes it). An observable that exists for only one side of a
    # comparison cannot decide it. Pod count is what a forecasting controller
    # and a queue-length autoscaler both ultimately move, in both directions,
    # and it covers KEDA scaling, an EAC SetReplicas and an EAC mode switch
    # alike.
    #
    # Selected by POD NAME, not by label: cAdvisor series carry only
    # namespace/pod/container, so `ktwin/twin-interface` and
    # `serving.knative.dev/service` -- the labels this would rather match on
    # -- are simply not present. Verified live 13/09/2026: the naive
    # `pod=~"({ifaces})-.*"` also matches each interface's permanent
    # `-dispatcher-` Deployment, which was 6 of the 8 matching pods, so those
    # are excluded explicitly.
    "workload_pod_count": (
        'count(count by (pod) (container_memory_working_set_bytes{{namespace="{ns}", '
        'container!="", pod=~"({ifaces})-.*", pod!~".*-dispatcher-.*"}}))'
    ),
}


# --------------------------------------------------------------------------- #
# Measurement values that know where they came from
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Measurement:
    """One scalar input to a run record, with its provenance.

    ``source`` is ``"unavailable"`` exactly when ``value is None``; every
    other value names the real origin (``"k6"``, ``"prometheus"``,
    ``"cgroup"``, ``"sysfs"``, ``"emqtt-bench"``, ``"scenario"``,
    ``"config"``). ``detail`` always says enough to reconstruct what was
    attempted -- the exact PromQL, the file path, the summary field.
    """

    name: str
    value: float | None
    source: str
    detail: str

    @property
    def available(self) -> bool:
        return self.value is not None

    def to_json(self) -> dict[str, Any]:
        return {"name": self.name, "source": self.source, "detail": self.detail, "available": self.available}


@dataclass(frozen=True)
class SeriesMeasurement:
    """The series equivalent of :class:`Measurement`.

    An empty ``values`` tuple means unavailable; a series is never padded,
    truncated to a nominal length, or interpolated to a sample count it did
    not actually have.
    """

    name: str
    values: tuple[float, ...]
    source: str
    detail: str

    @property
    def available(self) -> bool:
        return bool(self.values)

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "source": self.source,
            "detail": self.detail,
            "available": self.available,
            "sample_count": len(self.values),
        }


def _unavailable(name: str, reason: str) -> Measurement:
    return Measurement(name=name, value=None, source="unavailable", detail=reason)


def _unavailable_series(name: str, reason: str) -> SeriesMeasurement:
    return SeriesMeasurement(name=name, values=(), source="unavailable", detail=reason)


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class CollectionConfig:
    """Where to read a real run from, and the bounds the fidelity monitors
    compare against.

    Loaded from JSON (``--collection-config``) so retargeting a different
    cluster -- a different Prometheus address, a different namespace, a
    RabbitMQ exporter that labels vhosts differently -- never requires a
    code edit. Unknown keys are rejected, matching ``matrix.py``'s own
    loaders: a typo in this file must fail loudly, not silently fall back
    to a default that then reports ``unavailable`` for a reason nobody can
    see.
    """

    prometheus_base_url: str = "http://localhost:9090"
    namespace: str = "ktwin"
    direction: str = "pt_to_dt"
    step: str = "15s"
    max_queue_depth: float = 1000.0
    # The RabbitMQ queue the MQTT plugin fills and mqtt-dispatcher drains:
    # the testbed's own ingestion point for the queue path (ADR-0023).
    ingress_queue: str = "mqtt-dispatcher-queue"
    max_generator_cpu_fraction: float = 0.5
    generator_slice: str = GENERATOR_SLICE
    generator_cgroup_path: str = DEFAULT_GENERATOR_CGROUP
    # The k3d cluster whose node containers are the SUT. `sut_cgroup_paths`
    # is filled in per run from this (`resolve_k3d_node_cgroups`); setting
    # it explicitly in the config overrides the resolution.
    k3d_cluster: str = DEFAULT_K3D_CLUSTER
    sut_cgroup_paths: tuple[str, ...] = ()
    cpu_sysfs_root: str = CPU_SYSFS_ROOT
    rapl_path: str = DEFAULT_RAPL_PATH
    # Per-twin ODTE targets, keyed by twin interface. H4's whole claim is
    # "keeps ODTE above its per-twin target", so the targets are an input to
    # the measurement and must come from the same declared source the
    # controller uses -- src/manifests/overlays/ generates both, and
    # src/tests/test_manifests.py cross-checks that they agree.
    odte_targets: Mapping[str, float] = field(default_factory=dict)
    queries: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_QUERIES))

    _KEYS = (
        "prometheus_base_url", "namespace", "direction", "step", "max_queue_depth", "ingress_queue",
        "max_generator_cpu_fraction", "generator_slice", "generator_cgroup_path",
        "k3d_cluster", "sut_cgroup_paths",
        "cpu_sysfs_root", "rapl_path", "odte_targets", "queries",
    )

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> "CollectionConfig":
        unknown = sorted(set(payload) - set(cls._KEYS) - {"note", "doc_ref"})
        if unknown:
            raise ValueError(f"collection config has unknown key(s): {unknown}")
        kwargs = {key: payload[key] for key in cls._KEYS if key in payload}
        if "sut_cgroup_paths" in kwargs:
            kwargs["sut_cgroup_paths"] = tuple(kwargs["sut_cgroup_paths"])
        if "queries" in kwargs:
            merged = dict(DEFAULT_QUERIES)
            merged.update(kwargs["queries"])
            unknown_queries = sorted(set(kwargs["queries"]) - set(DEFAULT_QUERIES))
            if unknown_queries:
                raise ValueError(f"collection config has unknown query name(s): {unknown_queries}")
            kwargs["queries"] = merged
        return cls(**kwargs)

    @classmethod
    def from_json_file(cls, path: str, *, read_text: Callable[[str], str | None]) -> "CollectionConfig":
        text = read_text(path)
        if text is None:
            raise FileNotFoundError(f"collection config not readable: {path}")
        return cls.from_mapping(json.loads(text))

    # PromQL's smallest valid range is 1s; `[0s]` is a parse error, not an
    # empty result. FOUND LIVE 12/09/2026 on the first real campaign run:
    # the load commands exited immediately (no k6 binary installed), so the
    # run window was a few milliseconds wide, `int(round(0.03))` rendered
    # `[0s]`, and Prometheus answered HTTP 400. The harness reported that
    # correctly as "unavailable" -- but with a misleading reason, blaming
    # the query rather than the window, which is exactly the kind of
    # wrong-but-plausible diagnosis that costs an afternoon.
    MIN_RANGE_SECONDS = 1

    def render(
        self,
        query_name: str,
        *,
        window_seconds: float,
        quantile: float | None = None,
        interfaces: Sequence[str] = (),
    ) -> str:
        template = self.queries[query_name]
        return template.format(
            ns=self.namespace,
            direction=self.direction,
            window=f"{max(int(round(window_seconds)), self.MIN_RANGE_SECONDS)}s",
            q="" if quantile is None else f"{quantile:g}",
            ifaces="|".join(sorted(interfaces)),
            ingress_queue=self.ingress_queue,
        )

    def step_seconds(self) -> float:
        """``step`` as a number of seconds.

        Only the ``<integer><unit>`` forms Prometheus itself accepts are
        parsed, and an unparseable step falls back to 15 s rather than
        raising: this is used to size a lookback, not to produce a
        measurement, and a wrong lookback is recoverable where a crashed
        collection is not.
        """
        units = {"s": 1.0, "m": 60.0, "h": 3600.0}
        text = self.step.strip()
        if len(text) > 1 and text[-1] in units:
            try:
                return float(text[:-1]) * units[text[-1]]
            except ValueError:
                pass
        return 15.0


# --------------------------------------------------------------------------- #
# Host readers (cgroup v2, sysfs)
# --------------------------------------------------------------------------- #


def parse_cpu_list(text: str | None) -> tuple[int, ...] | None:
    """Parse a kernel CPU list (``"0-3,8"``) into CPU ids, or ``None`` if
    it is absent, empty or malformed."""
    if text is None:
        return None
    cpus: list[int] = []
    for part in text.strip().split(","):
        part = part.strip()
        if not part:
            continue
        start, sep, end = part.partition("-")
        try:
            lo = int(start)
            hi = int(end) if sep else lo
        except ValueError:
            return None
        if hi < lo:
            return None
        cpus.extend(range(lo, hi + 1))
    return tuple(cpus) or None


def present_cpus(read_text: Callable[[str], str | None], *, root: str = CPU_SYSFS_ROOT) -> tuple[int, ...] | None:
    return parse_cpu_list(read_text(f"{root}/present"))


_THROTTLE_COUNTERS = ("core_throttle_count", "package_throttle_count")


def read_throttle_count(read_text: Callable[[str], str | None], *, root: str = CPU_SYSFS_ROOT) -> int | None:
    """Every present CPU's core and package throttle counters, summed; or
    ``None`` where they cannot all be read (every non-Linux host, Linux
    without the thermal_throttle sysfs interface, or any single CPU's
    counter missing).

    A partial sum is ``None``, not the sum of what was readable: the
    monitor's question is whether *any* CPU throttled, and an unread CPU
    cannot answer it. The kernel keeps both counters per logical CPU (SMT
    siblings share a core's counter and ``package_throttle_count`` differs
    between CPUs of one package), so the total over-counts distinct events;
    only zero versus non-zero of its before/after delta is meaningful, which
    is all ``fidelity.check_throttling_events`` asks."""
    cpus = present_cpus(read_text, root=root)
    if cpus is None:
        return None
    total = 0
    for cpu in cpus:
        for counter in _THROTTLE_COUNTERS:
            text = read_text(f"{root}/cpu{cpu}/thermal_throttle/{counter}")
            if text is None:
                return None
            try:
                total += int(text.strip())
            except ValueError:
                return None
    return total


def read_cpuset_cpus(read_text: Callable[[str], str | None], *, cgroup_path: str) -> tuple[int, ...] | None:
    """The CPUs a cgroup is pinned to, from its own ``cpuset.cpus``. ``None``
    when unreadable **or empty**: an empty ``cpuset.cpus`` means the cgroup
    inherits every CPU, i.e. it is not pinned at all."""
    return parse_cpu_list(read_text(f"{cgroup_path}/cpuset.cpus"))


def read_cgroup_set_cpus(read_text: Callable[[str], str | None], *, cgroup_paths: Sequence[str]) -> tuple[int, ...] | None:
    """The union of several cgroups' pinned CPUs, or ``None`` if any one of
    them is unpinned or unreadable. The SUT's node containers share one
    CPU list, so its capacity is the union, not the sum."""
    if not cgroup_paths:
        return None
    union: set[int] = set()
    for path in cgroup_paths:
        cpus = read_cpuset_cpus(read_text, cgroup_path=path)
        if cpus is None:
            return None
        union.update(cpus)
    return tuple(sorted(union))


def read_cpuset_cpu_count(read_text: Callable[[str], str | None], *, cgroup_path: str) -> int | None:
    """How many CPUs a cpuset holds, parsed from its ``cpuset.cpus`` list
    (``"0-3,8"`` style). Needed to turn a CPU-seconds delta into a
    *fraction*: a cpuset with four cores that burned four CPU-seconds in one
    second was fully busy, not 400% busy."""
    cpus = read_cpuset_cpus(read_text, cgroup_path=cgroup_path)
    return len(cpus) if cpus is not None else None


def read_cpuset_cpu_seconds(read_text: Callable[[str], str | None], *, cgroup_path: str) -> float | None:
    """Cumulative CPU-seconds for one cpuset, via the existing
    :func:`collect.read_container_resource_stats` cgroup-v2 reader."""
    stats = collect.read_container_resource_stats(read_text, cgroup_path=cgroup_path)
    return stats.cpu_usage_seconds if stats.available else None


def read_cgroup_set_cpu_seconds(read_text: Callable[[str], str | None], *, cgroup_paths: Sequence[str]) -> float | None:
    """Summed cumulative CPU-seconds over several cgroups, or ``None`` if
    the set is empty or any member is unreadable (a partial sum would
    under-report the SUT and still look like a measurement)."""
    if not cgroup_paths:
        return None
    total = 0.0
    for path in cgroup_paths:
        seconds = read_cpuset_cpu_seconds(read_text, cgroup_path=path)
        if seconds is None:
            return None
        total += seconds
    return total


def cgroup_is_populated(read_text: Callable[[str], str | None], *, cgroup_path: str) -> bool:
    """``cgroup.events``' ``populated 1``: some process lives in this
    cgroup or any descendant. Used instead of ``cgroup.procs`` because k3s
    evacuates its own init into a ``/init`` child, so a node container's
    scope can have no processes of its own while its subtree is full."""
    text = read_text(f"{cgroup_path}/cgroup.events")
    if text is None:
        return False
    return any(line.split() == ["populated", "1"] for line in text.splitlines())


def resolve_k3d_node_cgroups(
    runner: CommandRunner,
    read_text: Callable[[str], str | None],
    *,
    cluster: str = DEFAULT_K3D_CLUSTER,
    cgroup_root: str = CGROUP_ROOT,
) -> tuple[str, ...] | None:
    """The host cgroup of every container of k3d cluster ``cluster``, or
    ``None`` if any step fails -- no container found, ``docker`` failing, a
    ``/proc/<pid>/cgroup`` unreadable, or a container's cgroup not
    identifiable.

    Resolved from the running containers rather than configured, because a
    docker-<id>.scope name changes whenever a container is recreated. Each
    container's init PID gives its cgroup path; k3s moves that PID into an
    ``/init`` child of the container's cgroup, so the path is cut back to the
    component that names the container's own ID."""
    listed = runner.run(
        ["docker", "ps", "--filter", f"label=k3d.cluster={cluster}", "--format", "{{.ID}}"], timeout=30.0
    )
    if listed.returncode != 0:
        return None
    ids = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    if not ids:
        return None
    inspected = runner.run(["docker", "inspect", "-f", "{{.Id}} {{.State.Pid}}", *ids], timeout=30.0)
    if inspected.returncode != 0:
        return None
    paths: list[str] = []
    for line in inspected.stdout.splitlines():
        parts = line.split()
        if not parts:
            continue
        if len(parts) != 2 or not parts[1].isdigit() or parts[1] == "0":
            return None
        full_id, pid = parts
        cgroup_text = read_text(f"/proc/{pid}/cgroup")
        if cgroup_text is None:
            return None
        unified = [l.split(":", 2)[2] for l in cgroup_text.splitlines() if l.startswith("0::")]
        if not unified:
            return None
        components = unified[0].strip().split("/")
        owning = [i for i, c in enumerate(components) if full_id in c]
        if not owning:
            return None
        paths.append(cgroup_root + "/".join(components[: owning[0] + 1]))
    if len(paths) != len(ids):
        return None
    return tuple(sorted(paths))


def generator_argv(argv: Sequence[str], *, slice_name: str = GENERATOR_SLICE) -> list[str]:
    """Wrap one load-generator command so it runs inside the generator
    slice: pinned to that slice's AllowedCPUs and charged to its cgroup.
    ``--scope`` runs the command in the foreground with its own stdout and
    exit status, which is what every generator parser here reads.
    ``systemd-run`` against the system manager needs root; the campaign
    runs as root anyway, because RAPL is root-only."""
    return ["systemd-run", "--scope", "--quiet", "--collect", f"--slice={slice_name}", "--", *argv]


def _len_or_none(values: Sequence[Any] | None) -> int | None:
    return len(values) if values is not None else None


def cpu_fraction(
    *,
    name: str,
    before: float | None,
    after: float | None,
    elapsed_seconds: float,
    cpu_count: int | None,
    cgroup_path: str,
) -> Measurement:
    """Mean CPU utilisation over a run, as a fraction of the cpuset's own
    capacity. Returns ``unavailable`` unless every input is real.

    A delta of zero is also ``unavailable``: over a real run neither the
    generators nor the cluster can have used no CPU at all, so zero means
    the cgroup read was not the one the work ran in (the generators were
    launched outside the slice, say), and reporting it as 0.0 would pass the
    generator-versus-SUT monitor on a reading of nothing."""
    if before is None or after is None:
        return _unavailable(name, f"{cgroup_path}/cpu.stat not readable on this host")
    if cpu_count is None:
        return _unavailable(
            name, f"{cgroup_path}/cpuset.cpus not readable or not pinned, cannot normalise CPU-seconds"
        )
    if elapsed_seconds <= 0:
        return _unavailable(name, "run window was zero-length; a CPU fraction over it is undefined")
    if after - before <= 0:
        return _unavailable(
            name,
            f"no CPU time charged to {cgroup_path} over the run; the work did not run in this cgroup",
        )
    fraction = (after - before) / (elapsed_seconds * cpu_count)
    return Measurement(
        name=name,
        value=round(fraction, 6),
        source="cgroup",
        detail=(
            f"{after - before:.3f} CPU-seconds over {elapsed_seconds:.1f}s "
            f"across {cpu_count} CPU(s) in {cgroup_path}"
        ),
    )


# --------------------------------------------------------------------------- #
# Prometheus readers
# --------------------------------------------------------------------------- #


def _query(
    http: HttpClient,
    config: CollectionConfig,
    name: str,
    query_name: str,
    *,
    start: float,
    end: float,
    window_seconds: float,
    quantile: float | None = None,
    reduce: str = "mean",
) -> Measurement:
    """One Prometheus range query reduced to a scalar.

    ``reduce`` is ``"mean"`` (a rate averaged over the window) or ``"last"``
    (a cumulative ``increase()`` whose final sample *is* the answer).
    """
    query = config.render(query_name, window_seconds=window_seconds, quantile=quantile)
    try:
        result = collect.query_range(http, query, start, end, step=config.step)
    except (HttpError, ValueError) as exc:
        return _unavailable(name, f"Prometheus query failed ({exc}); query was: {query}")
    values = [v for v in result.values() if not (math.isnan(v) or math.isinf(v))]
    if not values:
        return _unavailable(
            name,
            f"Prometheus returned no finite samples -- the metric is not being scraped on this "
            f"cluster, or has no data in the window; query was: {query}",
        )
    value = (sum(values) / len(values)) if reduce == "mean" else values[-1]
    return Measurement(
        name=name,
        source="prometheus",
        value=round(value, 6),
        detail=f"{reduce} of {len(values)} sample(s) from: {query}",
    )


def _query_series(
    http: HttpClient,
    config: CollectionConfig,
    name: str,
    query_name: str,
    *,
    start: float,
    end: float,
    window_seconds: float,
) -> SeriesMeasurement:
    query = config.render(query_name, window_seconds=window_seconds)
    try:
        result = collect.query_range(http, query, start, end, step=config.step)
    except (HttpError, ValueError) as exc:
        return _unavailable_series(name, f"Prometheus query failed ({exc}); query was: {query}")
    values = tuple(v for v in result.values() if not (math.isnan(v) or math.isinf(v)))
    if not values:
        return _unavailable_series(
            name,
            f"Prometheus returned no finite samples -- the metric is not being scraped on this "
            f"cluster, or has no data in the window; query was: {query}",
        )
    return SeriesMeasurement(
        name=name, values=values, source="prometheus", detail=f"{len(values)} sample(s) from: {query}"
    )


# --------------------------------------------------------------------------- #
# H4: the fraction of the run each twin spent at or above its ODTE target
# --------------------------------------------------------------------------- #


ODTE_COMPONENT_METRICS = ("ktwin_odte", "ktwin_timeliness", "ktwin_reliability", "ktwin_availability")


def odte_instance_series(
    http: HttpClient, config: CollectionConfig, *, start: float, end: float,
) -> dict[str, Any]:
    """Every ODTE component per twin instance over the window, verbatim.

    Small (tens of instances x one sample per scrape step) and the only way
    to recompute ODTE-derived metrics after Prometheus's retention passes:
    a weakest-instance view, a different warm-up cut, timeliness alone.
    Each metric that cannot be read says why instead of being left out.
    """
    out: dict[str, Any] = {"start_epoch_seconds": start, "end_epoch_seconds": end, "step": config.step, "metrics": {}}
    for metric in ODTE_COMPONENT_METRICS:
        try:
            result = collect.query_range(http, metric, start, end, step=config.step)
        except (HttpError, ValueError) as exc:
            out["metrics"][metric] = {"error": f"Prometheus query failed ({exc})"}
            continue
        series = {}
        for labels, points in result.series:
            key = "/".join(
                labels.get(k, "-") for k in ("twin_interface", "twin_instance", "direction")
            )
            series[key] = [[ts, None if (math.isnan(v) or math.isinf(v)) else v] for ts, v in points]
        out["metrics"][metric] = series
    return out


def odte_above_target(
    http: HttpClient,
    config: CollectionConfig,
    *,
    start: float,
    end: float,
    window_seconds: float,
) -> tuple[Measurement, Measurement]:
    """H4's decision metric, and its weakest-link companion.

    Returns ``(mean_across_interfaces, weakest_interface)``. ADR-0008 requires
    aggregates to be reported ALONGSIDE, never instead of, the per-instance
    view, and in both a mean and a weakest-link form -- so both are computed
    here and both reach the run record.

    Method. One range query returns ``ktwin_odte`` as a series per twin
    interface. Each interface's samples are compared against ITS OWN target,
    and its above-target fraction is the count at or above divided by the
    count of samples. The run's figure is the mean of those per-interface
    fractions, NOT a pooled count over all samples: pooling would let a
    high-frequency interface dominate the number, so a platform that kept one
    chatty twin healthy while failing five quiet ones would score well.

    Two honest limitations, stated because they bound what the number means:

    - This is a fraction of SAMPLES, which estimates a fraction of time only
      at the resolution of the scrape interval. A breach shorter than one
      scrape can be missed entirely. The estimate is stated as such in the
      measurement's own detail string.
    - An interface with no samples in the window contributes nothing rather
      than contributing a zero. A twin that emitted no events did not spend
      the window below target; it was not observed at all, and ADR-0016's
      rule applies as much within a metric as between metrics.
    """
    name, weakest_name = "odte_ge_target_fraction", "odte_ge_target_fraction_weakest"
    if not config.odte_targets:
        reason = (
            "no per-twin ODTE targets configured; H4 compares each interface against its own "
            "target, so a missing target set makes the metric undefined rather than zero"
        )
        return _unavailable(name, reason), _unavailable(weakest_name, reason)

    query = config.render("odte_series", window_seconds=window_seconds)
    try:
        result = collect.query_range(http, query, start, end, step=config.step)
    except (HttpError, ValueError) as exc:
        reason = f"Prometheus query failed ({exc}); query was: {query}"
        return _unavailable(name, reason), _unavailable(weakest_name, reason)

    per_interface: dict[str, list[float]] = {}
    for labels, points in result.series:
        interface = labels.get("twin_interface")
        if interface is None:
            continue
        finite = [v for _ts, v in points if not (math.isnan(v) or math.isinf(v))]
        if finite:
            per_interface.setdefault(interface, []).extend(finite)

    fractions: dict[str, float] = {}
    unknown: list[str] = []
    for interface, values in sorted(per_interface.items()):
        target = config.odte_targets.get(interface)
        if target is None:
            unknown.append(interface)
            continue
        fractions[interface] = sum(1 for v in values if v >= target) / len(values)

    if not fractions:
        reason = (
            f"no ktwin_odte samples for any interface with a configured target "
            f"(saw {sorted(per_interface)}, configured {sorted(config.odte_targets)}); "
            f"query was: {query}"
        )
        return _unavailable(name, reason), _unavailable(weakest_name, reason)

    detail_suffix = ""
    if unknown:
        # Loud, not silent: an interface emitting ODTE with no configured
        # target is a configuration gap, and averaging without it quietly
        # narrows what H4 was tested on.
        detail_suffix = f"; IGNORED {sorted(unknown)} (emitting ktwin_odte with no configured target)"

    mean = sum(fractions.values()) / len(fractions)
    worst_interface = min(fractions, key=lambda k: fractions[k])
    shared = (
        f"over {len(fractions)} interface(s) {sorted(fractions)}, each against its own target; "
        f"fraction of SAMPLES at or above target (estimates a fraction of time at the "
        f"{config.step} scrape resolution){detail_suffix}"
    )
    return (
        Measurement(name, round(mean, 6), "prometheus", f"mean of per-interface fractions {shared}"),
        Measurement(
            weakest_name, round(fractions[worst_interface], 6), "prometheus",
            f"weakest interface {worst_interface!r} {shared}",
        ),
    )


# --------------------------------------------------------------------------- #
# H2: reaction time to an injected degradation
# --------------------------------------------------------------------------- #


def reaction_time(
    http: HttpClient,
    config: CollectionConfig,
    *,
    onset_epoch_seconds: float | None,
    window_end: float,
    window_seconds: float,
    interfaces: Sequence[str] = (),
    stimulus_detail: str = "",
) -> Measurement:
    """H2: seconds from the run's stimulus to the platform first changing how
    much is running in response.

    The stimulus is a degradation injection in a degradation scenario and the
    first burst step in a burst scenario (:func:`harness.inject.resolve_stimulus`,
    which also supplies ``stimulus_detail`` saying which and how it was known).
    The pre-registered criterion this metric decides names one scenario of
    each kind, so measuring only against injections would have left every
    burst run with no metric and quietly halved that criterion's evidence.

    The observable is the count of twin-workload pods (ADR-0018). The
    reasoning for that choice, and why the EAC's own far more precise action
    counters cannot be used, is in ``DEFAULT_QUERIES["workload_pod_count"]``
    above -- in short, the reference arm of the criterion this metric decides
    has no EAC at all.

    Method: sample the count across the injection and afterwards, take the
    count at the onset as the baseline, and report the offset of the first
    sample that differs from it. Any difference counts, in either direction:
    a burst is answered by scaling out and a device drop-out by scaling in,
    and both are the platform reacting.

    Three honest bounds, each of which is also in the returned measurement's
    own provenance string:

    - **Resolution is the scrape interval** (``config.step``), so a reaction
      faster than one scrape is reported as one scrape. Reaction times here
      are expected in tens of seconds against KEDA's own 30 s default polling
      interval, so this is coarse rather than degenerate.
    - **No reaction is unavailable, not the window length.** Recording
      ``window_end - onset`` would present a censored observation as a
      measurement, and it would be the largest value in the sample every
      time -- systematically flattering whichever arm reacted least. A run in
      which nothing changed says exactly that.
    - The baseline is the count at the onset, so a scale that was *already*
      under way when the degradation landed is indistinguishable from a
      reaction to it. That is a property of the observable, not of this code.
    """
    name = "reaction_time"
    if onset_epoch_seconds is None:
        return _unavailable(
            name,
            stimulus_detail
            or "this run has no stimulus instant, so there is nothing to measure a reaction against",
        )
    if not interfaces:
        return _unavailable(
            name,
            "no twin interfaces named, so twin-workload pods cannot be told apart from platform "
            "pods in a count that has no workload labels to select on",
        )

    step = config.step_seconds()
    # One step of lookback, so the sample AT the onset has a predecessor and
    # a change landing exactly on the onset boundary is still visible as one.
    start = onset_epoch_seconds - step
    if window_end <= onset_epoch_seconds:
        return _unavailable(
            name,
            f"the run window closed at {window_end:.0f}, at or before the stimulus at "
            f"{onset_epoch_seconds:.0f}: there was no period after it to observe",
        )

    query = config.render(
        "workload_pod_count", window_seconds=window_seconds, interfaces=tuple(interfaces)
    )
    try:
        result = collect.query_range(http, query, start, window_end, step=config.step)
    except (HttpError, ValueError) as exc:
        return _unavailable(name, f"Prometheus query failed ({exc}); query was: {query}")

    points: list[tuple[float, float]] = []
    for _labels, series_points in result.series:
        points.extend((ts, v) for ts, v in series_points if not (math.isnan(v) or math.isinf(v)))
    points.sort()
    if not points:
        return _unavailable(
            name,
            f"Prometheus returned no finite samples for the workload pod count -- cAdvisor is not "
            f"being scraped on this cluster, or no pod matched; query was: {query}",
        )

    at_or_before = [v for ts, v in points if ts <= onset_epoch_seconds]
    after = [(ts, v) for ts, v in points if ts > onset_epoch_seconds]
    if not at_or_before:
        return _unavailable(
            name,
            f"no workload pod-count sample at or before the stimulus at "
            f"{onset_epoch_seconds:.0f}, so there is no baseline the reaction would be a change "
            f"from; query was: {query}",
        )
    if not after:
        return _unavailable(
            name,
            f"no workload pod-count sample after the stimulus at {onset_epoch_seconds:.0f}; "
            f"query was: {query}",
        )

    baseline = at_or_before[-1]
    for ts, value in after:
        if value != baseline:
            return Measurement(
                name, round(ts - onset_epoch_seconds, 3), "prometheus",
                f"first change in twin-workload pod count after the stimulus: {baseline:g} -> "
                f"{value:g} at +{ts - onset_epoch_seconds:.1f}s. Stimulus: {stimulus_detail}. "
                f"Resolution is the {config.step} scrape interval, so a faster reaction reads as "
                f"one scrape. Query: {query}",
            )

    observed = window_end - onset_epoch_seconds
    return _unavailable(
        name,
        f"the twin-workload pod count never moved from {baseline:g} in the {observed:.0f}s between "
        f"the stimulus and the end of the run: the platform did not react within the window. "
        f"Recorded as unmeasured rather than as {observed:.0f}s, because a censored observation "
        f"reported as a measurement would be the largest value in every sample and would flatter "
        f"whichever arm reacted least (ADR-0018). Query: {query}",
    )


# --------------------------------------------------------------------------- #
# H3: cold start to serving
# --------------------------------------------------------------------------- #


def cold_start_to_serving(
    runner: CommandRunner,
    *,
    namespace: str,
    window_start: float,
    window_end: float,
    interfaces: Sequence[str] = (),
) -> Measurement:
    """H3: median seconds from a twin-service pod being created to it being
    ready, for pods that started DURING this run.

    Source is the Kubernetes API rather than Prometheus, deliberately. A pod's
    own ``metadata.creationTimestamp`` and its ``Ready`` condition's
    ``lastTransitionTime`` are recorded by the API server itself, with no
    scrape interval in between and no exporter to deploy. Neither Knative nor
    the kubelet publishes this interval as a metric.

    The window filter is what makes it a COLD-start figure rather than a
    pod-age figure: a pod created before the run began was already warm, and
    including it would understate exactly the cost H3 is about. A run in
    which nothing cold-started reports unavailable, which is correct --
    there was no cold start to time.

    IDENTIFYING A TWIN-SERVICE POD. This is not a single label, and getting it
    wrong fails silently. Found live on 12/09/2026: selecting on
    ``ktwin/twin-interface`` matched **zero pods in the whole namespace**,
    because that label is on the *microservice* form's pod template, while a
    serverless-mode twin runs as a Knative revision labelled
    ``serving.knative.dev/service``. Serverless is the default mode and most
    of the campaign, so the metric would have been permanently, quietly
    unavailable -- and "no cold start occurred" is a perfectly plausible
    reading of that, which is what makes it dangerous.

    A pod is therefore counted when EITHER label names one of the twin
    interfaces under test. Passing the interface list explicitly (rather than
    matching any pod carrying either label) keeps the event store, the
    collector's own Knative services and every other platform component out
    of a figure that is supposed to be about twin services.

    SURVIVOR BIAS (docs/campaign-4-findings.md item 62). The pods are listed
    once, AFTER the window, so a pod created and removed inside the window
    (a Knative scale-up released by the scale-down delay before the run
    ended, a pod replaced at a mode switch) is never seen, and the number of
    pod starts is not recorded at all. The figure is therefore the median
    over pods that survived to the end of the run, and over-represents late
    starts. Its definition is unchanged because campaign 2/3 criteria name
    it; campaign 4 records carry the unbiased companion
    ``cold_start_to_ready_time_unbiased`` and the start counts ``pod_starts``
    and ``pod_starts_loaded`` from kube-state-metrics (harness.campaign4).
    """
    name = "cold_start_to_serving_time"
    if not interfaces:
        return _unavailable(
            name,
            "no twin interfaces named, so a twin-service pod cannot be told apart from a "
            "platform pod; passing the interface list is what keeps the event store and the "
            "collector out of an H3 figure",
        )
    wanted = set(interfaces)
    result = runner.run(["kubectl", "get", "pods", "-n", namespace, "-o", "json"], timeout=60.0)
    if result.returncode != 0:
        return _unavailable(name, f"kubectl get pods failed (exit {result.returncode}): {result.stderr[:160]}")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        return _unavailable(name, f"kubectl output was not JSON ({exc})")

    durations: list[tuple[str, float]] = []
    for pod in payload.get("items", []):
        metadata = pod.get("metadata", {})
        labels = metadata.get("labels", {}) or {}
        interface = labels.get("ktwin/twin-interface") or labels.get("serving.knative.dev/service")
        if interface not in wanted:
            continue
        created = _parse_k8s_time(metadata.get("creationTimestamp"))
        if created is None or not (window_start <= created <= window_end):
            continue
        ready_at = None
        for condition in pod.get("status", {}).get("conditions", []):
            if condition.get("type") == "Ready" and condition.get("status") == "True":
                ready_at = _parse_k8s_time(condition.get("lastTransitionTime"))
        if ready_at is None or ready_at < created:
            continue
        durations.append((interface, ready_at - created))

    if not durations:
        return _unavailable(
            name,
            f"no pod of {sorted(wanted)} was created between {window_start:.0f} and "
            f"{window_end:.0f}; nothing cold-started during this run, so there is no "
            f"cold-start time to report",
        )
    values = sorted(d for _iface, d in durations)
    middle = len(values) // 2
    value = values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2.0
    seen = sorted({iface for iface, _d in durations})
    return Measurement(
        name, round(value, 3), "kubernetes-api",
        f"median of {len(values)} pod(s) across {seen}, created during the run, from "
        f"creationTimestamp to the Ready condition (API-server timestamps, 1s resolution)",
    )


def _parse_k8s_time(value: str | None) -> float | None:
    """RFC 3339 as the Kubernetes API emits it (always UTC, 'Z'-suffixed)."""
    if not value:
        return None
    try:
        from datetime import datetime, timezone

        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (ValueError, TypeError):
        return None


# --------------------------------------------------------------------------- #
# H5 secondary: energy per event
# --------------------------------------------------------------------------- #


def joules_per_event(
    *,
    microjoules_before: float | None,
    microjoules_after: float | None,
    events_processed: float | None,
    range_microjoules: float | None = None,
) -> Measurement:
    """H5's secondary measure: whole-CPU-package Joules per processed event.

    RAPL's counter is cumulative microjoules, so the run's energy is the
    delta -- reading it once, as this harness used to, gives the machine's
    lifetime energy and not the run's.

    Two caveats are carried in the measurement's own detail rather than left
    to the reader. This is CPU-PACKAGE energy for the whole host, not the
    workload's share: no attempt is made here to attribute it, because
    per-container attribution is documented as unreliable and the
    CPU-proportional split belongs in the analysis, not the collector. And
    RAPL wraps -- a negative delta means the counter rolled over during the
    run. The width is never guessed: it is the kernel's own
    ``max_energy_range_uj``, read alongside the counter. With it, one wrap
    is corrected. On the measurement machine the range is 262,143 J, which
    wraps roughly every one to two hours at package power, so about one 900 s
    window in seven crosses a wrap, and until 28/09/2026 each such run lost
    its energy figure. More than one wrap inside a window cannot be seen
    from two readings; it would need a window several times longer than the
    wrap period, which no scenario here has. Without the range, a wrapped
    counter is still reported as unavailable.
    """
    name = "joules_per_event"
    if microjoules_before is None or microjoules_after is None:
        return _unavailable(
            name,
            "RAPL energy counter not readable (root-only since Linux 5.10, and absent entirely "
            "on non-x86 hosts); this is why H5's Joules measure is registered as exploratory",
        )
    if events_processed is None or events_processed <= 0:
        return _unavailable(name, "no processed-event count, so energy per event is undefined")
    delta_uj = microjoules_after - microjoules_before
    wrap_note = ""
    if delta_uj < 0:
        if not range_microjoules or range_microjoules <= 0:
            return _unavailable(
                name,
                f"RAPL counter went backwards ({microjoules_before:.0f} -> {microjoules_after:.0f} uJ): "
                f"it wrapped during the run, and without max_energy_range_uj its width is not assumed here",
            )
        delta_uj += range_microjoules
        wrap_note = f" The counter wrapped once; corrected by max_energy_range_uj ({range_microjoules:.0f} uJ)."
    joules = delta_uj / 1_000_000.0
    return Measurement(
        name, round(joules / events_processed, 9), "rapl",
        f"{joules:.1f} J of CPU-package energy over the run / {events_processed:.0f} events. "
        f"WHOLE-HOST package energy, not this workload's attributed share.{wrap_note}",
    )


# --------------------------------------------------------------------------- #
# H2/H3: operator actions
# --------------------------------------------------------------------------- #


def manual_tuning_actions(read_text: Callable[[str], str | None], *, overlay_patch_path: str | None) -> Measurement:
    """H3: how many per-twin scaling decisions an operator had to make for
    this arm to run at all.

    Counted from the arm's own Twin Interface patches
    (``src/manifests/overlays/<system>/twin-interfaces.yaml``): every
    interface whose ``service.autoScaling`` block sets a bound other than the
    upstream default is one replica count a human chose. A fixed-replica
    baseline therefore scores one per interface; ``ours-rule`` scores zero,
    because the controller decides instead. Since 24/09/2026 every arm's
    patch carries a block that resets the bounds first, so the mere presence
    of a block is not a decision (ADR-0028).

    This is a deterministic property of the deployment rather than a noisy
    measurement, which is exactly why docs/pre-registration.md registers it
    as a THRESHOLD criterion (must be zero) rather than a statistical
    comparison. It will be identical across every run of an arm, and that is
    correct -- it is a fact about the arm.
    """
    name = "manual_tuning_actions"
    if not overlay_patch_path:
        return _unavailable(
            name,
            "the system under test names no overlay patch file, so the number of per-twin "
            "tuning decisions it required cannot be counted",
        )
    text = read_text(overlay_patch_path)
    if text is None:
        return _unavailable(name, f"{overlay_patch_path} not readable")
    count = count_hand_chosen_bounds(text)
    return Measurement(
        name, float(count), "overlay",
        f"{count} interface(s) in {overlay_patch_path} set autoScaling bounds other than the "
        f"upstream default (no minScale, maxScale 20), i.e. a replica count a human chose "
        f"rather than the controller",
    )


def manual_interventions(read_text: Callable[[str], str | None], *, log_path: str | None) -> Measurement:
    """H2: operator actions taken DURING the run, target zero.

    Read from an intervention log the operator appends to -- one
    non-comment line per action. The campaign driver never writes to it.

    On zero being a real observation rather than a fabricated one (ADR-0016
    forbids the latter): the harness drove this run start to finish and took
    no action itself, and it provides the channel through which a human
    records one. An absent or empty log therefore means "no intervention was
    recorded", which is information, not an absence of information. The
    provenance string says exactly that, so the basis is auditable rather
    than assumed. If the log path itself is not configured, the metric is
    unavailable -- because then there was no channel, and nobody could have
    recorded an intervention even if they made one.
    """
    name = "manual_interventions"
    if not log_path:
        return _unavailable(
            name,
            "no intervention log configured, so an operator action during this run could not "
            "have been recorded; absence of evidence is not evidence of absence",
        )
    text = read_text(log_path)
    if text is None:
        return Measurement(
            name, 0.0, "harness",
            f"no interventions recorded: {log_path} does not exist, and the campaign driver "
            f"performed none itself",
        )
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    return Measurement(
        name, float(len(lines)), "harness",
        f"{len(lines)} intervention(s) recorded in {log_path}",
    )


# --------------------------------------------------------------------------- #
# Load-generator summaries
# --------------------------------------------------------------------------- #

_EMQTT_PUB_SUCC_RE = re.compile(r"pub_succ\s*\(?\s*total\s*\)?\s*[:=]\s*(\d+)", re.IGNORECASE)
_EMQTT_PUB_FAIL_RE = re.compile(r"pub_fail\s*\(?\s*total\s*\)?\s*[:=]\s*(\d+)", re.IGNORECASE)


@dataclass(frozen=True)
class EmqttBenchSummary:
    """The two counters the queue path needs out of ``emqtt_bench pub``.

    UNVERIFIED against a real ``emqtt_bench`` binary: no such binary has
    been available in any environment this repository has been developed
    in, so the regexes below are written against emqtt-bench's documented
    ``pub_succ``/``pub_fail`` counter names and must be re-checked the
    first time a real one runs (the harness reports ``unavailable`` rather
    than a wrong number if they do not match, so a mismatch is loud).
    """

    published: int | None
    failed: int | None


def parse_emqtt_bench_output(text: str) -> EmqttBenchSummary:
    succ = _EMQTT_PUB_SUCC_RE.search(text)
    fail = _EMQTT_PUB_FAIL_RE.search(text)
    return EmqttBenchSummary(
        published=int(succ.group(1)) if succ else None,
        failed=int(fail.group(1)) if fail else None,
    )


def _sum_emqtt_summaries(load_stdout: Sequence[str]) -> EmqttBenchSummary | None:
    """Total the queue generator's counters across every shard that reported.

    A ``device_dropout`` run publishes from two concurrent shards (ADR-0018),
    so there are two ``pub_succ(total)`` lines to add rather than one to pick.

    A shard that produced **no** parseable counters is not treated as having
    published nothing: ``invoke.sh`` deliberately declines to print a total
    when any of its own segments could not be read, and summing the shards
    that did report would then quietly understate the run. The whole summary
    goes unavailable instead, which is what makes the drop-count monitor fail
    loudly rather than pass on a partial total.
    """
    parsed = [parse_emqtt_bench_output(stdout) for stdout in load_stdout]
    reporting = [p for p in parsed if p.published is not None]
    if not reporting:
        return None
    if any(p.failed is None for p in reporting):
        return EmqttBenchSummary(published=None, failed=None)
    return EmqttBenchSummary(
        published=sum(p.published or 0 for p in reporting),
        failed=sum(p.failed or 0 for p in reporting),
    )


def _k6_summary_from_stdout(stdout: str) -> collect.K6Summary | None:
    """Parse the JSON object k6's ``handleSummary`` writes to stdout.

    k6 emits its progress output on the same stream, so the payload is
    located as the last balanced top-level JSON object rather than by
    parsing the whole stream -- and a stream with no such object returns
    ``None`` (reported as ``unavailable``), never a default-valued summary.
    """
    start = stdout.find("{")
    while start != -1:
        try:
            payload = json.loads(stdout[start:])
        except json.JSONDecodeError as exc:
            # json raises with the position where the object ended; if the
            # object parsed cleanly up to trailing output, take that prefix.
            if exc.pos > 0:
                try:
                    payload = json.loads(stdout[start : start + exc.pos])
                except json.JSONDecodeError:
                    start = stdout.find("{", start + 1)
                    continue
            else:
                start = stdout.find("{", start + 1)
                continue
        if isinstance(payload, Mapping) and "metrics" in payload:
            return collect.parse_k6_summary(payload)
        start = stdout.find("{", start + 1)
    return None


# --------------------------------------------------------------------------- #
# The collected run
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class LiveRunData:
    """Everything ``run.py`` needs from one real run.

    ``scalars``/``series`` carry provenance; :meth:`data` flattens them into
    the same key set ``run.py``'s synthetic path produces, with ``None`` for
    every input that was not measured.
    """

    scalars: dict[str, Measurement]
    series: dict[str, SeriesMeasurement]
    # Raw per-instance series kept verbatim in the record (fidelity), so a
    # later analysis can recompute what the scalars summarise. Campaign 1
    # kept none, and its ODTE could not be recomputed once Prometheus's 6 h
    # retention had passed (04/10/2026).
    instance_series: dict[str, Any] = field(default_factory=dict)
    # Campaign 2 extras that are data, not metrics: per-queue depth, CPU by
    # platform namespace, per-instance ODTE fractions, the reaction outcome,
    # field managers seen (harness.campaign2).
    campaign2: dict[str, Any] = field(default_factory=dict)
    # Campaign 4 extras (harness.campaign4): per-interface cost and churn,
    # per-queue ready/unacked series, the per-run series and phases, the
    # scaling settings in force, managedFields entries, quota and dispatcher
    # revisions.
    campaign4: dict[str, Any] = field(default_factory=dict)

    def data(self) -> dict[str, Any]:
        out: dict[str, Any] = {name: m.value for name, m in self.scalars.items()}
        for name, s in self.series.items():
            out[name] = list(s.values)
        return out

    def provenance(self) -> dict[str, Any]:
        return {
            "scalars": {name: m.to_json() for name, m in sorted(self.scalars.items())},
            "series": {name: s.to_json() for name, s in sorted(self.series.items())},
            "unavailable": sorted(self.unavailable_names()),
        }

    def unavailable_names(self) -> list[str]:
        return [n for n, m in self.scalars.items() if not m.available] + [
            n for n, s in self.series.items() if not s.available
        ]


def intended_rate_hz(profile: Mapping[str, Any] | None, *, duration_seconds: float | None = None) -> Measurement:
    """The scenario's own declared target rate -- an input to the run, not a
    measurement of it, hence ``source="scenario"``.

    A ``trace_replay`` profile has no single target rate by construction, so
    it is reported unavailable rather than given a nominal stand-in: the
    arrival-rate fidelity monitor is simply not meaningful for a replayed
    trace, and saying so is more use than comparing against an invented
    number (``run.py``'s synthetic path uses a labelled placeholder there,
    which is fine for shape-testing and not for a real run).
    """
    name = "intended_rate_hz"
    if profile is None:
        return _unavailable(name, "scenario declares no arrival_rate_profile")
    kind = profile.get("type")
    if kind in ("burst_ramp", "duty_cycle", "staircase"):
        # Campaign 2 (ADR-0029) profiles. Until 24/10/2026 these fell through
        # to "unrecognised", so every capacity-burst and low-duty run failed
        # the arrival-rate monitor on "not measured" (bring-up-log.md).
        if duration_seconds is None or duration_seconds <= 0:
            return _unavailable(name, f"{kind} mean requires the scenario duration")
        try:
            value = _campaign2_profile_mean(profile, int(duration_seconds))
        except (KeyError, TypeError, ValueError) as exc:
            return _unavailable(name, f"malformed {kind} profile: {exc}")
        scope = " (load interface only)" if profile.get("rate_is_load_only") else ""
        return Measurement(name, value, "scenario", f"mean of the {kind} schedule over {duration_seconds:g}s{scope}")
    if kind == "ramp":
        value = (float(profile["start_rate_hz"]) + float(profile["end_rate_hz"])) / 2.0
        return Measurement(name, value, "scenario", f"mean of ramp {profile['start_rate_hz']}..{profile['end_rate_hz']} Hz")
    if kind == "burst":
        if duration_seconds is None or duration_seconds <= 0:
            return _unavailable(name, "burst mean requires the scenario duration")
        burst_seconds = float(profile["burst_duration_seconds"]) * int(profile["burst_count"])
        if burst_seconds >= duration_seconds:
            return _unavailable(name, "burst windows leave no baseline interval")
        baseline = float(profile["baseline_rate_hz"])
        burst = float(profile["burst_rate_hz"])
        value = (baseline * (duration_seconds - burst_seconds) + burst * burst_seconds) / duration_seconds
        return Measurement(name, value, "scenario", f"duration-weighted burst mean over {duration_seconds:g}s")
    if kind == "trace_replay":
        return _unavailable(
            name,
            "trace_replay has no single target arrival rate; the achieved-vs-intended monitor "
            "does not apply to a replayed trace (docs/evaluation.md)",
        )
    return _unavailable(name, f"unrecognised arrival_rate_profile type {kind!r}")


def _campaign2_profile_mean(profile: Mapping[str, Any], duration: int) -> float:
    """Mean rate of a campaign 2 profile over ``duration`` seconds.

    Mirrors ``rate_at_second`` in ``experiments/configs/mqtt-replay/
    smart_city.py``, the publisher that produces the load, second by second.
    The duplication is deliberate and pinned by a test against every
    scenario in scenarios.json, as with ``inject.first_burst_onset_seconds``:
    the publisher is a script beside its ``replay`` module, not a package
    this one can import.
    """
    kind = profile["type"]
    if kind == "staircase":
        steps = [(float(step["rate_hz"]), int(step["seconds"])) for step in profile["steps"]]
        total, elapsed = 0.0, 0
        for rate, seconds in steps:
            used = max(0, min(seconds, duration - elapsed))
            total += rate * used
            elapsed += used
        total += steps[-1][0] * (duration - elapsed)
        return total / duration
    if kind == "burst_ramp":
        base = float(profile["base_rate_hz"])
        ramp, hold = int(profile["ramp_seconds"]), int(profile["hold_seconds"])
        last = int(profile["first_onset_seconds"]) + (int(profile["cycles"]) - 1) * int(profile["spacing_seconds"])
        if last + ramp + hold > duration:
            raise ValueError("the last cycle does not fit within the scenario duration")
        extra = ramp * (float(profile["ramp_to_hz"]) - base) / 2.0 + hold * (float(profile["hold_rate_hz"]) - base)
        return base + int(profile["cycles"]) * extra / duration
    if kind == "duty_cycle":
        first = int(profile["first_onset_seconds"])
        active = int(profile["active_seconds"])
        period = active + int(profile["idle_seconds"])
        active_count = sum(1 for second in range(first, duration) if (second - first) % period < active)
        idle = float(profile.get("idle_rate_hz", 0.0))
        return (float(profile["active_rate_hz"]) * active_count + idle * (duration - active_count)) / duration
    raise ValueError(f"not a campaign 2 profile: {kind!r}")


def collect_live_run_data(
    *,
    scenario: ScenarioDef,
    config: CollectionConfig,
    http: HttpClient,
    read_text: Callable[[str], str | None],
    load_stdout: Sequence[str],
    window_start: float,
    window_end: float,
    throttle_count_before: int | None,
    throttle_count_after: int | None,
    cpu_before: Mapping[str, float | None],
    cpu_after: Mapping[str, float | None],
    rapl_before: float | None = None,
    rapl_after: float | None = None,
    rapl_range: float | None = None,
    runner: CommandRunner | None = None,
    overlay_patch_path: str | None = None,
    intervention_log_path: str | None = None,
    stimulus_onset_epoch: float | None = None,
    stimulus_detail: str = "",
    reaction_horizon_seconds: float | None = None,
    td_by_interface: Mapping[str, float] | None = None,
    scaling_settings: Mapping[str, Any] | None = None,
) -> LiveRunData:
    """Read one real run's inputs from every source, in one place.

    ``window_start``/``window_end`` are wall-clock (epoch) seconds bounding
    the load, used both as the Prometheus range and as the denominator for
    the cpuset CPU fractions. ``load_stdout`` is the stdout of each load
    command in ``build_load_commands`` order, so a k6 summary and an
    emqtt-bench report can both be recovered without this function running
    anything itself.
    """
    elapsed = max(window_end - window_start, 0.0)
    window_seconds = elapsed if elapsed > 0 else float(scenario.duration_seconds)

    scalars: dict[str, Measurement] = {}
    series: dict[str, SeriesMeasurement] = {}

    # A run whose load generation failed to start leaves a window far
    # shorter than the scenario asked for. Every cumulative metric over
    # such a window is meaningless, and the *reason* matters more than the
    # values -- so it is recorded as its own entry rather than left to be
    # inferred from a set of unrelated-looking unavailabilities.
    if elapsed < CollectionConfig.MIN_RANGE_SECONDS:
        scalars["degenerate_window"] = Measurement(
            "degenerate_window", elapsed, "harness",
            f"the load window was only {elapsed:.3f}s -- load generation did not run for the "
            f"scenario's {scenario.duration_seconds:.0f}s, so every range-based metric below "
            f"covers a window the run did not actually have",
        )

    scalars["intended_rate_hz"] = intended_rate_hz(
        scenario.arrival_rate_profile, duration_seconds=scenario.duration_seconds
    )

    # --- load generators ---------------------------------------------------
    k6_summary: collect.K6Summary | None = None
    # SUMMED across every parseable queue-generator output, not taken from
    # the first: a device-dropout run splits the publisher into two
    # concurrent shards (ADR-0018), and taking one shard's counters would
    # under-report the run's drops by exactly the other shard's share.
    emqtt = _sum_emqtt_summaries(load_stdout)
    for stdout in load_stdout:
        if k6_summary is None:
            k6_summary = _k6_summary_from_stdout(stdout)

    throughput = _query_series(
        http, config, "throughput_series", "event_rate",
        start=window_start, end=window_end, window_seconds=window_seconds,
    )
    series["throughput_series"] = throughput

    has_http = bool(scenario.generator.get("http"))
    has_queue = bool(scenario.generator.get("queue"))
    if has_queue:
        if emqtt is not None and emqtt.published is not None and emqtt.failed is not None:
            scalars["queue_achieved_rate_hz"] = Measurement(
                "queue_achieved_rate_hz", emqtt.published / float(scenario.duration_seconds),
                "mqtt-publisher", f"{emqtt.published} successful publishes over declared scenario duration",
            )
            scalars["queue_publish_failures"] = Measurement(
                "queue_publish_failures", float(emqtt.failed), "mqtt-publisher", "pub_fail(total) counter"
            )
            profile = scenario.arrival_rate_profile or {}
            if profile.get("rate_is_load_only"):
                # Campaign 2: the intended rate is the load interface's own,
                # with the device cadence on top, so the comparison must count
                # that interface's publishes alone. Counting every publish
                # put each campaign 2 run several percent over its intended
                # rate against a 1% tolerance (24/10/2026, bring-up-log.md).
                from . import campaign2  # lazy: campaign2 imports this module

                # The interface the top-level profile describes: the single
                # load_interface, or the first of load_interfaces (campaign 4).
                load_interface = primary_loaded_interface(scenario.generator)
                count = campaign2.parse_published(load_stdout).get(load_interface)
                scalars["queue_achieved_rate_hz"] = (
                    Measurement(
                        "queue_achieved_rate_hz", count / float(scenario.duration_seconds), "mqtt-publisher",
                        f"{count} {load_interface} publishes (PUBLISHED line) over declared scenario duration; "
                        "the profile is the load interface's own rate",
                    )
                    if count is not None else
                    _unavailable("queue_achieved_rate_hz", f"no PUBLISHED line for load interface {load_interface}")
                )
        else:
            scalars["queue_achieved_rate_hz"] = _unavailable("queue_achieved_rate_hz", "no complete MQTT publisher counters")
            scalars["queue_publish_failures"] = _unavailable("queue_publish_failures", "no complete MQTT publisher counters")
    if has_http and k6_summary is not None:
        scalars["http_failed_rate"] = (
            Measurement("http_failed_rate", k6_summary.http_failed_rate, "k6", "http_req_failed rate")
            if k6_summary.http_failed_rate is not None else
            _unavailable("http_failed_rate", "k6 summary lacks http_req_failed rate")
        )
        scalars["achieved_rate_hz"] = Measurement(
            "achieved_rate_hz", k6_summary.achieved_rate_hz, "k6",
            f"{k6_summary.iterations} iterations over the k6-reported test duration",
        )
        if has_queue and (emqtt is None or emqtt.failed is None):
            scalars["dropped_iterations"] = _unavailable("dropped_iterations", "MQTT publisher failures not measured")
        else:
            queue_failures = emqtt.failed if has_queue and emqtt else 0
            scalars["dropped_iterations"] = Measurement(
                "dropped_iterations", float(k6_summary.dropped_iterations + queue_failures), "k6+mqtt",
                f"k6 dropped_iterations={k6_summary.dropped_iterations}; MQTT pub_fail={queue_failures}"
            )
    else:
        if has_http:
            scalars["http_failed_rate"] = _unavailable("http_failed_rate", "HTTP generator has no parseable k6 summary")
            scalars["achieved_rate_hz"] = _unavailable("achieved_rate_hz", "HTTP generator has no parseable k6 summary")
            scalars["dropped_iterations"] = _unavailable("dropped_iterations", "HTTP generator has no parseable k6 drop counter")
        else:
            # Queue-only scenarios (no `generator.http` entry) never produce a
            # k6 summary. The publisher's own acknowledged count is then the
            # achieved rate, per ADR-0016 decision 4: the generator wins when
            # it ran, because it reports what was OFFERED. Until 26/09/2026
            # this branch used the rate the collector observed downstream,
            # which made the arrival-rate validity gate depend on how well the
            # system under test delivered: a rehearsal run that published all
            # 20240 scheduled messages, every one acknowledged, was invalidated
            # for the 1.47% the SUT had not yet delivered. A gate conditioned
            # on the outcome excludes exactly the runs where the SUT did badly.
            # The observed rate stays the fallback when no publisher reported.
            queue_rate = scalars.get("queue_achieved_rate_hz")
            if queue_rate is not None and queue_rate.available:
                scalars["achieved_rate_hz"] = Measurement(
                    "achieved_rate_hz", queue_rate.value, "mqtt-publisher",
                    f"{queue_rate.detail} (queue-only scenario: the publisher reports what was offered)",
                )
            elif throughput.available:
                mean = sum(throughput.values) / len(throughput.values)
                scalars["achieved_rate_hz"] = Measurement(
                    "achieved_rate_hz", round(mean, 6), "prometheus",
                    "mean observed event rate (no HTTP generator in this scenario, so no k6 summary)",
                )
            else:
                scalars["achieved_rate_hz"] = _unavailable(
                    "achieved_rate_hz", "no k6 summary in load output and no Prometheus event-rate samples"
                )
            if emqtt is not None and emqtt.published is not None and emqtt.failed is not None:
                scalars["dropped_iterations"] = Measurement(
                    "dropped_iterations", float(emqtt.failed), "emqtt-bench",
                    f"emqtt-bench pub_fail={emqtt.failed} (pub_succ={emqtt.published})",
                )
            else:
                scalars["dropped_iterations"] = _unavailable(
                    "dropped_iterations",
                    "no k6 summary and no parseable emqtt-bench pub_succ/pub_fail counters in load output",
                )

    # --- latency -----------------------------------------------------------
    k6_latency = {
        "latency_p50_ms": k6_summary.http_req_duration_p50 if k6_summary else None,
        "latency_p90_ms": k6_summary.http_req_duration_p90 if k6_summary else None,
        "latency_p95_ms": k6_summary.http_req_duration_p95 if k6_summary else None,
        "latency_p99_ms": k6_summary.http_req_duration_p99 if k6_summary else None,
    }
    for key, quantile in (("latency_p50_ms", 0.5), ("latency_p90_ms", 0.9), ("latency_p95_ms", 0.95), ("latency_p99_ms", 0.99)):
        from_k6 = k6_latency[key]
        if from_k6 is not None:
            scalars[key] = Measurement(key, float(from_k6), "k6", f"k6 http_req_duration {key}")
            continue
        scalars[key] = _query(
            http, config, key, "latency_quantile",
            start=window_start, end=window_end, window_seconds=window_seconds,
            quantile=quantile, reduce="mean",
        )

    # --- queue depth -------------------------------------------------------
    series["ingress_queue_depth_samples"] = _query_series(
        http, config, "ingress_queue_depth_samples", "ingress_queue_depth",
        start=window_start, end=window_end, window_seconds=window_seconds,
    )
    series["queue_depth_samples"] = _query_series(
        http, config, "queue_depth_samples", "queue_depth",
        start=window_start, end=window_end, window_seconds=window_seconds,
    )
    scalars["max_queue_depth"] = Measurement(
        "max_queue_depth", float(config.max_queue_depth), "config",
        "queue-depth bound from the collection config, not a measurement",
    )

    # --- CPU, per cpuset ---------------------------------------------------
    scalars["generator_cpu_fraction"] = cpu_fraction(
        name="generator_cpu_fraction",
        before=cpu_before.get("generator"), after=cpu_after.get("generator"),
        elapsed_seconds=elapsed,
        cpu_count=read_cpuset_cpu_count(read_text, cgroup_path=config.generator_cgroup_path),
        cgroup_path=config.generator_cgroup_path,
    )
    scalars["sut_cpu_fraction"] = cpu_fraction(
        name="sut_cpu_fraction",
        before=cpu_before.get("sut"), after=cpu_after.get("sut"),
        elapsed_seconds=elapsed,
        cpu_count=_len_or_none(read_cgroup_set_cpus(read_text, cgroup_paths=config.sut_cgroup_paths)),
        cgroup_path=", ".join(config.sut_cgroup_paths) or f"k3d cluster {config.k3d_cluster!r} (node cgroups not resolved)",
    )
    scalars["max_generator_cpu_fraction"] = Measurement(
        "max_generator_cpu_fraction", float(config.max_generator_cpu_fraction), "config",
        "generator CPU bound from the collection config, not a measurement",
    )

    # --- throttling --------------------------------------------------------
    if throttle_count_before is None or throttle_count_after is None:
        scalars["throttle_event_count"] = _unavailable(
            "throttle_event_count",
            f"{config.cpu_sysfs_root}/cpu*/thermal_throttle/{{core,package}}_throttle_count not all readable on this host",
        )
    else:
        delta = throttle_count_after - throttle_count_before
        scalars["throttle_event_count"] = Measurement(
            "throttle_event_count", float(delta), "sysfs",
            f"sum of core+package throttle counts over {config.cpu_sysfs_root}/present: "
            f"{throttle_count_before} -> {throttle_count_after}",
        )

    # --- cost proxy and event count ---------------------------------------
    scalars["cpu_seconds"] = _query(
        http, config, "cpu_seconds", "sut_cpu_seconds",
        start=window_start, end=window_end, window_seconds=window_seconds, reduce="last",
    )
    scalars["events_processed"] = _query(
        http, config, "events_processed", "events_total",
        start=window_start, end=window_end, window_seconds=window_seconds, reduce="last",
    )
    events = scalars["events_processed"]
    if events.available and events.value is not None:
        scalars["events_processed"] = replace(events, value=float(int(events.value)))

    # --- H4: the central claim's decision metric ---------------------------
    mean_above, weakest_above = odte_above_target(
        http, config, start=window_start, end=window_end, window_seconds=window_seconds
    )
    scalars["odte_ge_target_fraction"] = mean_above
    scalars["odte_ge_target_fraction_weakest"] = weakest_above

    # --- H3 -----------------------------------------------------------------
    scalars["manual_tuning_actions"] = manual_tuning_actions(
        read_text, overlay_patch_path=overlay_patch_path
    )
    if runner is not None:
        scalars["cold_start_to_serving_time"] = cold_start_to_serving(
            runner, namespace=config.namespace,
            window_start=window_start, window_end=window_end,
            # The interfaces under test are exactly those with a declared ODTE
            # target: one list, used by the controller, the H4 metric and this.
            interfaces=tuple(config.odte_targets),
        )
    else:
        scalars["cold_start_to_serving_time"] = _unavailable(
            "cold_start_to_serving_time", "no command runner available to query the Kubernetes API"
        )

    # --- H2 -----------------------------------------------------------------
    scalars["manual_interventions"] = manual_interventions(
        read_text, log_path=intervention_log_path
    )
    scalars["reaction_time"] = reaction_time(
        http, config,
        onset_epoch_seconds=stimulus_onset_epoch,
        window_end=window_end,
        window_seconds=window_seconds,
        interfaces=tuple(config.odte_targets),
        stimulus_detail=stimulus_detail,
    )

    # --- H5 secondary -------------------------------------------------------
    scalars["joules_per_event"] = joules_per_event(
        microjoules_before=rapl_before,
        microjoules_after=rapl_after,
        events_processed=scalars["events_processed"].value,
        range_microjoules=rapl_range,
    )

    instance_series = odte_instance_series(http, config, start=window_start, end=window_end)

    # --- Campaign 2 (ADR-0029): metrics read from what the twins did -------
    from . import campaign2  # lazy: campaign2 imports this module

    sut_before, sut_after = cpu_before.get("sut"), cpu_after.get("sut")
    node_cpu = (sut_after - sut_before) if (sut_before is not None and sut_after is not None
                                            and sut_after > sut_before) else None
    log_count = scalars["manual_interventions"].value if scalars["manual_interventions"].available else None
    c2_scalars, c2_extras = campaign2.collect_campaign2(
        http, config,
        window_start=window_start, window_end=window_end, load_stdout=load_stdout,
        stimulus_onset_epoch=stimulus_onset_epoch, reaction_horizon_seconds=reaction_horizon_seconds,
        node_cpu_seconds=node_cpu, runner=runner, intervention_log_count=log_count,
    )
    scalars.update(c2_scalars)

    # --- Campaign 4 (docs/campaign-4-findings.md): additive, new names only --
    from . import campaign4  # lazy: campaign4 imports this module

    c4_scalars, c4_extras = campaign4.collect_campaign4(
        http, config,
        window_start=window_start, window_end=window_end, load_stdout=load_stdout,
        scenario_profile=scenario.arrival_rate_profile,
        scenario_duration_seconds=float(scenario.duration_seconds),
        loaded_interface=primary_loaded_interface(scenario.generator),
        td_by_interface=td_by_interface, runner=runner, intervention_log_count=log_count,
        scaling_settings=scaling_settings,
    )
    scalars.update(c4_scalars)
    scalars.update(campaign4.collect_secondary_loaded(
        http, config, scenario=scenario, primary_scalars=c4_scalars, extras=c4_extras,
        window_start=window_start, window_end=window_end, load_stdout=load_stdout,
        td_by_interface=td_by_interface,
    ))
    return LiveRunData(scalars=scalars, series=series, instance_series=instance_series, campaign2=c2_extras,
                       campaign4=c4_extras)
