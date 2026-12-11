"""Collection: Prometheus range-query snapshots, k6/wrk2 summary parsing,
pod/container resource stats, energy readings and the environment manifest.

Prometheus access goes through ``ktwin_common.httpclient.HttpClient`` (real
transport ``UrllibTransport``, tests use ``FakeTransport``) so this module
never opens a socket directly, matching every other component in this
repository (ADR-0013).
"""

from __future__ import annotations

import json
import platform
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from ktwin_common.httpclient import HttpClient

from .runner import CommandRunner

__all__ = [
    "EnvironmentManifest",
    "K6Summary",
    "PromRangeResult",
    "Wrk2Summary",
    "collect_metrics",
    "get_git_sha",
    "get_image_digests",
    "parse_k6_summary",
    "parse_prom_range_response",
    "parse_wrk2_output",
    "query_range",
    "read_container_resource_stats",
    "read_environment_manifest",
    "read_versions_env",
]


# --------------------------------------------------------------------------- #
# Prometheus range queries
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class PromRangeResult:
    """One metric's range-query result: a list of ``(series_labels,
    [(timestamp, value), ...])`` pairs (usually one series per instance)."""

    query: str
    series: tuple[tuple[dict, tuple[tuple[float, float], ...]], ...]

    def values(self) -> list[float]:
        """All sample values across all series, in response order --
        convenient for feeding a single-series query straight into the
        fidelity/steady-state checks."""
        out: list[float] = []
        for _labels, points in self.series:
            out.extend(value for _ts, value in points)
        return out


def parse_prom_range_response(payload: Mapping[str, Any], *, query: str) -> PromRangeResult:
    """Parse a Prometheus ``/api/v1/query_range`` JSON response (matrix
    result type) into a :class:`PromRangeResult`."""
    if payload.get("status") != "success":
        raise ValueError(f"Prometheus query_range did not succeed: {payload}")
    data = payload.get("data", {})
    if data.get("resultType") != "matrix":
        raise ValueError(f"expected resultType 'matrix', got {data.get('resultType')!r}")
    series = []
    for entry in data.get("result", []):
        labels = dict(entry.get("metric", {}))
        points = tuple((float(ts), float(value)) for ts, value in entry.get("values", []))
        series.append((labels, points))
    return PromRangeResult(query=query, series=tuple(series))


def query_range(http: HttpClient, query: str, start: float, end: float, *, step: str = "15s") -> PromRangeResult:
    """One Prometheus range query, via the injected :class:`HttpClient`."""
    payload = http.get_json("api/v1/query_range", params={"query": query, "start": start, "end": end, "step": step})
    return parse_prom_range_response(payload, query=query)


def collect_metrics(
    http: HttpClient, metric_queries: Mapping[str, str], start: float, end: float, *, step: str = "15s"
) -> dict[str, PromRangeResult]:
    """Run :func:`query_range` for every named query in ``metric_queries``."""
    return {name: query_range(http, query, start, end, step=step) for name, query in metric_queries.items()}


# --------------------------------------------------------------------------- #
# k6 / wrk2 summary parsing
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class K6Summary:
    """The fields collect.py needs from a k6 ``handleSummary`` JSON payload.

    docs/evaluation.md: "a run is valid only if dropped_iterations = 0 and
    the achieved rate is within 1% of target, both reported."
    """

    dropped_iterations: int
    iterations: int
    achieved_rate_hz: float
    http_failed_rate: float | None
    http_req_duration_p50: float | None
    http_req_duration_p90: float | None
    http_req_duration_p95: float | None
    http_req_duration_p99: float | None


def parse_k6_summary(payload: Mapping[str, Any]) -> K6Summary:
    """Parse a k6 summary JSON object (as written by
    ``experiments/configs/k6/*.js``'s ``handleSummary``): the standard
    ``metrics.<name>.values``/``.rate`` shape k6 itself produces."""
    metrics = payload.get("metrics", {})

    def _metric_value(name: str, key: str, default: float | None = None) -> float | None:
        metric = metrics.get(name)
        if metric is None:
            return default
        values = metric.get("values", metric)
        return values.get(key, default)

    dropped = _metric_value("dropped_iterations", "count", 0.0) or 0.0
    iterations = _metric_value("iterations", "count", 0.0) or 0.0
    duration_s = payload.get("state", {}).get("testRunDurationMs", 0.0) / 1000.0
    achieved_rate = (iterations / duration_s) if duration_s > 0 else 0.0
    return K6Summary(
        dropped_iterations=int(dropped),
        iterations=int(iterations),
        achieved_rate_hz=achieved_rate,
        http_failed_rate=_metric_value("http_req_failed", "rate"),
        http_req_duration_p50=_metric_value("http_req_duration", "med"),
        http_req_duration_p90=_metric_value("http_req_duration", "p(90)"),
        http_req_duration_p95=_metric_value("http_req_duration", "p(95)"),
        http_req_duration_p99=_metric_value("http_req_duration", "p(99)"),
    )


@dataclass(frozen=True)
class Wrk2Summary:
    """The fields collect.py needs from a wrk2 text report (HdrHistogram,
    intended-start latency recording -- independent coordinated-omission
    cross-check, docs/evaluation.md)."""

    requests: int
    duration_seconds: float
    latency_p50_ms: float | None
    latency_p99_ms: float | None


_WRK2_LATENCY_RE = re.compile(r"^\s*(50|99)\.000%\s+([\d.]+)(ms|s|us)\s*$", re.MULTILINE)
_WRK2_REQUESTS_RE = re.compile(r"(\d+)\s+requests in ([\d.]+)(us|ms|s|m|h)\b")


def _wrk2_to_ms(value: float, unit: str) -> float:
    return {"us": value / 1000.0, "ms": value, "s": value * 1000.0}[unit]


def parse_wrk2_output(text: str) -> Wrk2Summary:
    """Parse wrk2's plain-text report. Only the fields this harness needs
    are extracted; wrk2 is a cross-check tool only (unmaintained -- see
    experiments/configs/wrk2/README.md), so this parser is deliberately
    minimal."""
    requests_match = _WRK2_REQUESTS_RE.search(text)
    requests = int(requests_match.group(1)) if requests_match else 0
    duration = (
        float(requests_match.group(2)) * {"us": 1e-6, "ms": 1e-3, "s": 1.0,
                                          "m": 60.0, "h": 3600.0}[requests_match.group(3)]
        if requests_match else 0.0
    )
    p50 = p99 = None
    for match in _WRK2_LATENCY_RE.finditer(text):
        percentile, value, unit = match.group(1), float(match.group(2)), match.group(3)
        ms = _wrk2_to_ms(value, unit)
        if percentile == "50":
            p50 = ms
        else:
            p99 = ms
    return Wrk2Summary(requests=requests, duration_seconds=duration, latency_p50_ms=p50, latency_p99_ms=p99)


# --------------------------------------------------------------------------- #
# Pod/container resource stats (cgroup v2)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ContainerResourceStats:
    available: bool
    cpu_usage_seconds: float | None
    memory_current_bytes: int | None
    note: str


def read_container_resource_stats(read_text: Callable[[str], str | None], *, cgroup_path: str) -> ContainerResourceStats:
    """Read cgroup v2 ``cpu.stat``/``memory.current`` for one container's
    cgroup. Degrades gracefully -- no cluster containers exist in this
    environment, so this always returns ``available=False`` here."""
    cpu_stat = read_text(f"{cgroup_path}/cpu.stat")
    memory_current = read_text(f"{cgroup_path}/memory.current")
    if cpu_stat is None and memory_current is None:
        return ContainerResourceStats(False, None, None, f"{cgroup_path} not readable in this environment")
    cpu_usage_seconds = None
    if cpu_stat is not None:
        for line in cpu_stat.splitlines():
            if line.startswith("usage_usec"):
                cpu_usage_seconds = int(line.split()[1]) / 1_000_000.0
    memory_bytes = int(memory_current.strip()) if memory_current is not None else None
    return ContainerResourceStats(True, cpu_usage_seconds, memory_bytes, "read from cgroup v2")


# --------------------------------------------------------------------------- #
# Environment manifest
# --------------------------------------------------------------------------- #


def read_versions_env(read_text: Callable[[str], str | None], *, path: str) -> dict[str, str]:
    """Parse ``KEY=value`` lines from ``src/manifests/platform/versions.env``.
    Returns an empty dict, never raises, when the file is not present
    (task #24, deployment manifests, may not have written it yet)."""
    text = read_text(path)
    if text is None:
        return {}
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        out[key.strip()] = value.strip()
    return out


@dataclass(frozen=True)
class EnvironmentManifest:
    kernel: str
    cpu_model: str
    governor: str | None
    turbo_disabled: bool | None
    component_versions: dict[str, str]
    image_digests: dict[str, str]
    git_sha: str


def get_git_sha(runner: CommandRunner, *, cwd: str | None = None, short_length: int = 12) -> str:
    """Resolve the current git SHA via the injected :class:`CommandRunner`
    (never invoked directly by this module). Degrades to a clearly-labelled
    placeholder if git is unavailable or ``cwd`` is not a repository -- never
    raises, since a missing SHA must not stop a dry run.

    ``safe.directory=*``: the campaign service runs as root against a
    checkout another user owns, which git refuses with "dubious ownership".
    Every one of campaign 1's 350 records carries the placeholder for that
    reason (04/10/2026). The probe only reads, so lifting the check is safe."""
    result = runner.run(
        ["git", "-c", "safe.directory=*", "rev-parse", f"--short={short_length}", "HEAD"], cwd=cwd, timeout=10.0
    )
    sha = result.stdout.strip()
    if result.returncode == 0 and sha:
        return sha
    return "0000000unknown"


def get_image_digests(runner: CommandRunner, *, namespace: str = "ktwin") -> dict[str, str]:
    """``image -> imageID`` for every container running in ``namespace``,
    from the pods' own status. Empty when kubectl fails or answers nothing
    parseable: no digest is ever guessed. An image running under two IDs
    keeps both, comma-separated, which is itself worth seeing in a record.

    Until 04/10/2026 nothing passed digests to :func:`read_environment_manifest`,
    so ``environment.image_digests`` was ``{}`` in every campaign-1 record.
    """
    result = runner.run(["kubectl", "get", "pods", "-n", namespace, "-o", "json"], timeout=30.0)
    if result.returncode != 0:
        return {}
    try:
        items = json.loads(result.stdout).get("items", [])
    except (json.JSONDecodeError, AttributeError):
        return {}
    seen: dict[str, set[str]] = {}
    for pod in items:
        status = pod.get("status", {}) if isinstance(pod, dict) else {}
        for container in (status.get("initContainerStatuses") or []) + (status.get("containerStatuses") or []):
            image, image_id = container.get("image"), container.get("imageID")
            if image and image_id:
                seen.setdefault(image, set()).add(image_id)
    return {image: ",".join(sorted(ids)) for image, ids in sorted(seen.items())}


def read_environment_manifest(
    *,
    read_text: Callable[[str], str | None],
    runner: CommandRunner,
    cwd: str | None = None,
    versions_env_path: str = "src/manifests/platform/versions.env",
    image_digests: Mapping[str, str] | None = None,
) -> EnvironmentManifest:
    """Build the per-run environment manifest: kernel, CPU model, governor,
    turbo state, image digests, git SHA, component versions."""
    kernel_text = read_text("/proc/version")
    kernel = kernel_text.strip() if kernel_text is not None else platform.uname().release
    cpuinfo = read_text("/proc/cpuinfo")
    cpu_model = "unknown"
    if cpuinfo is not None:
        for line in cpuinfo.splitlines():
            if line.lower().startswith("model name"):
                cpu_model = line.split(":", 1)[1].strip()
                break
    governor_text = read_text("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")
    governor = governor_text.strip() if governor_text is not None else None
    turbo_text = read_text("/sys/devices/system/cpu/intel_pstate/no_turbo")
    turbo_disabled = (turbo_text.strip() == "1") if turbo_text is not None else None
    return EnvironmentManifest(
        kernel=kernel,
        cpu_model=cpu_model,
        governor=governor,
        turbo_disabled=turbo_disabled,
        component_versions=read_versions_env(read_text, path=versions_env_path),
        image_digests=dict(image_digests or {}),
        git_sha=get_git_sha(runner, cwd=cwd),
    )
