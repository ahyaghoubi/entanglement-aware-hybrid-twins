"""A minimal Prometheus text-exposition registry (no client library needed).

Only what the thesis needs is implemented: counters, gauges and cumulative
histograms with labels, rendered in the Prometheus text format v0.0.4.

The histogram matters most. ADR-0005 §3 pins the ODTE implementation to a
histogram of the per-update observation ``o`` with an *explicit bucket boundary
at the twin's desired timeliness* ``T_d``, so that

    T(T_d, t, O) = increase(bucket{le="T_d"}) / increase(count)

computes Eq. (4) exactly in PromQL. :meth:`Histogram.observe` therefore keeps
cumulative bucket counts, and :func:`format_bucket_bound` renders bounds the
way PromQL matchers expect.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Sequence

__all__ = [
    "Counter",
    "Gauge",
    "Histogram",
    "Registry",
    "format_bucket_bound",
]

_LabelKey = tuple[tuple[str, str], ...]


def format_bucket_bound(value: float) -> str:
    """Render a histogram bucket bound as Prometheus does.

    Integral bounds keep a trailing ``.0`` so that a PromQL matcher written as
    ``le="0.2"`` or ``le="1.0"`` matches the exposed series exactly.
    """
    if math.isinf(value):
        return "+Inf"
    text = repr(float(value))
    return text


def _escape_label_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _render_labels(pairs: Sequence[tuple[str, str]]) -> str:
    if not pairs:
        return ""
    inner = ",".join(f'{name}="{_escape_label_value(value)}"' for name, value in pairs)
    return "{" + inner + "}"


class _Metric:
    def __init__(self, name: str, documentation: str, labelnames: Sequence[str] = ()) -> None:
        self.name = name
        self.documentation = documentation
        self.labelnames = tuple(labelnames)
        self._lock = threading.Lock()

    def _key(self, labels: Mapping[str, str] | None) -> _LabelKey:
        labels = labels or {}
        unexpected = set(labels) - set(self.labelnames)
        if unexpected:
            raise ValueError(
                f"metric {self.name} got unexpected labels {sorted(unexpected)}; "
                f"declared {list(self.labelnames)}"
            )
        missing = set(self.labelnames) - set(labels)
        if missing:
            raise ValueError(
                f"metric {self.name} missing labels {sorted(missing)}"
            )
        return tuple((name, str(labels[name])) for name in self.labelnames)

    def render(self) -> list[str]:  # pragma: no cover - overridden
        raise NotImplementedError


class Counter(_Metric):
    """A monotonically increasing counter."""

    def __init__(self, name: str, documentation: str, labelnames: Sequence[str] = ()) -> None:
        super().__init__(name, documentation, labelnames)
        self._values: dict[_LabelKey, float] = {}

    def inc(self, labels: Mapping[str, str] | None = None, amount: float = 1.0) -> None:
        if amount < 0:
            raise ValueError("counters cannot decrease")
        key = self._key(labels)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + float(amount)

    def get(self, labels: Mapping[str, str] | None = None) -> float:
        return self._values.get(self._key(labels), 0.0)

    def render(self) -> list[str]:
        lines = [f"# HELP {self.name} {self.documentation}", f"# TYPE {self.name} counter"]
        for key in sorted(self._values):
            lines.append(f"{self.name}{_render_labels(key)} {self._values[key]!r}")
        return lines


class Gauge(_Metric):
    """A value that can go up or down."""

    def __init__(self, name: str, documentation: str, labelnames: Sequence[str] = ()) -> None:
        super().__init__(name, documentation, labelnames)
        self._values: dict[_LabelKey, float] = {}

    def set(self, value: float, labels: Mapping[str, str] | None = None) -> None:
        key = self._key(labels)
        with self._lock:
            self._values[key] = float(value)

    def get(self, labels: Mapping[str, str] | None = None) -> float | None:
        return self._values.get(self._key(labels))

    def clear(self, labels: Mapping[str, str] | None = None) -> None:
        key = self._key(labels)
        with self._lock:
            self._values.pop(key, None)

    def render(self) -> list[str]:
        lines = [f"# HELP {self.name} {self.documentation}", f"# TYPE {self.name} gauge"]
        for key in sorted(self._values):
            lines.append(f"{self.name}{_render_labels(key)} {self._values[key]!r}")
        return lines


@dataclass
class _HistogramSeries:
    bucket_counts: list[float]
    total_count: float = 0.0
    total_sum: float = 0.0


class Histogram(_Metric):
    """A cumulative histogram.

    ``buckets`` are upper bounds in ascending order; ``+Inf`` is appended
    automatically. Pass the twin's ``T_d`` as one of the bounds so Eq. (4) is
    exactly computable in PromQL (ADR-0005 §3).
    """

    def __init__(
        self,
        name: str,
        documentation: str,
        labelnames: Sequence[str] = (),
        buckets: Iterable[float] = (0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0),
    ) -> None:
        super().__init__(name, documentation, labelnames)
        bounds = [float(bound) for bound in buckets]
        if not bounds:
            raise ValueError("histogram needs at least one bucket bound")
        if any(math.isinf(bound) for bound in bounds):
            raise ValueError("do not pass +Inf; it is appended automatically")
        if bounds != sorted(bounds):
            raise ValueError(f"bucket bounds must be ascending, got {bounds}")
        if len(set(bounds)) != len(bounds):
            raise ValueError(f"bucket bounds must be unique, got {bounds}")
        self.upper_bounds: tuple[float, ...] = tuple(bounds) + (math.inf,)
        self._series: dict[_LabelKey, _HistogramSeries] = {}

    def observe(self, value: float, labels: Mapping[str, str] | None = None) -> None:
        key = self._key(labels)
        value = float(value)
        with self._lock:
            series = self._series.get(key)
            if series is None:
                series = _HistogramSeries(bucket_counts=[0.0] * len(self.upper_bounds))
                self._series[key] = series
            series.total_count += 1.0
            series.total_sum += value
            for index, bound in enumerate(self.upper_bounds):
                if value <= bound:
                    series.bucket_counts[index] += 1.0

    def count(self, labels: Mapping[str, str] | None = None) -> float:
        series = self._series.get(self._key(labels))
        return series.total_count if series else 0.0

    def cumulative_count(self, bound: float, labels: Mapping[str, str] | None = None) -> float:
        """Cumulative count at ``bound``; raises if ``bound`` is not a boundary."""
        series = self._series.get(self._key(labels))
        if series is None:
            return 0.0
        for index, candidate in enumerate(self.upper_bounds):
            if candidate == bound:
                return series.bucket_counts[index]
        raise ValueError(
            f"{bound} is not a bucket bound of {self.name}; bounds are {self.upper_bounds}"
        )

    def render(self) -> list[str]:
        lines = [f"# HELP {self.name} {self.documentation}", f"# TYPE {self.name} histogram"]
        for key in sorted(self._series):
            series = self._series[key]
            for index, bound in enumerate(self.upper_bounds):
                pairs = list(key) + [("le", format_bucket_bound(bound))]
                lines.append(
                    f"{self.name}_bucket{_render_labels(pairs)} {series.bucket_counts[index]!r}"
                )
            lines.append(f"{self.name}_sum{_render_labels(key)} {series.total_sum!r}")
            lines.append(f"{self.name}_count{_render_labels(key)} {series.total_count!r}")
        return lines


class Registry:
    """Holds metrics and renders the exposition payload."""

    def __init__(self) -> None:
        self._metrics: dict[str, _Metric] = {}
        self._lock = threading.Lock()

    def _register(self, metric: _Metric) -> _Metric:
        with self._lock:
            if metric.name in self._metrics:
                raise ValueError(f"metric {metric.name} already registered")
            self._metrics[metric.name] = metric
        return metric

    def counter(
        self, name: str, documentation: str, labelnames: Sequence[str] = ()
    ) -> Counter:
        return self._register(Counter(name, documentation, labelnames))  # type: ignore[return-value]

    def gauge(self, name: str, documentation: str, labelnames: Sequence[str] = ()) -> Gauge:
        return self._register(Gauge(name, documentation, labelnames))  # type: ignore[return-value]

    def histogram(
        self,
        name: str,
        documentation: str,
        labelnames: Sequence[str] = (),
        buckets: Iterable[float] = (0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 5.0),
    ) -> Histogram:
        return self._register(  # type: ignore[return-value]
            Histogram(name, documentation, labelnames, buckets)
        )

    def get(self, name: str) -> _Metric | None:
        return self._metrics.get(name)

    def render(self) -> str:
        """Return the full exposition payload (text format v0.0.4)."""
        chunks: list[str] = []
        for name in sorted(self._metrics):
            chunks.extend(self._metrics[name].render())
        return "\n".join(chunks) + "\n" if chunks else ""

    CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
