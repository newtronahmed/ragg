"""Minimal bounded-label metrics registry rendered in Prometheus text format."""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field

ALLOWED_LABELS = frozenset({"endpoint", "method", "status_class", "outcome", "model"})
ALLOWED_LABEL_VALUES: dict[str, frozenset[str]] = {
    "method": frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"}),
    "status_class": frozenset({"1xx", "2xx", "3xx", "4xx", "5xx"}),
    "outcome": frozenset(
        {
            "success",
            "error",
            "refusal",
            "invalid",
            "unauthorized",
            "not_found",
            "retry",
            "failed",
            "started",
            "deleted",
        }
    ),
    "endpoint": frozenset(
        {
            "/health",
            "/metrics",
            "/me",
            "/ask",
            "/documents",
            "/documents/{id}",
            "/documents/{id}/content",
            # Reserved for the multi-turn milestone; no route exists yet.
            "/conversations",
            "/conversations/{id}",
            "/unknown",
        }
    ),
    "model": frozenset({"openai/gpt-oss-20b", "bge-small-en-v1.5", "ms-marco-MiniLM-L-6-v2"}),
}
HISTOGRAM_BUCKETS = (5.0, 10.0, 25.0, 50.0, 100.0, 150.0, 250.0, 500.0, 1000.0, 2500.0, 5000.0)


def _validate_labels(labels: dict[str, str]) -> tuple[tuple[str, str], ...]:
    normalized: list[tuple[str, str]] = []
    for key, value in sorted(labels.items()):
        if key not in ALLOWED_LABELS:
            raise ValueError(f"label {key!r} is not allowed (high-cardinality risk)")
        allowed_values = ALLOWED_LABEL_VALUES.get(key)
        if allowed_values is not None and value not in allowed_values:
            raise ValueError(f"label {key!r} has unbounded value {value!r}")
        normalized.append((key, value))
    return tuple(normalized)


@dataclass
class _Histogram:
    buckets: dict[float, int] = field(default_factory=lambda: {b: 0 for b in HISTOGRAM_BUCKETS})
    count: int = 0
    total: float = 0.0


class MetricsRegistry:
    """In-memory counters and histograms with strict bounded-label validation."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
        self._histograms: dict[tuple[str, tuple[tuple[str, str], ...]], _Histogram] = {}
        self._counter_help: dict[str, str] = {}
        self._histogram_help: dict[str, str] = {}

    def increment(
        self, name: str, labels: dict[str, str] | None = None, amount: float = 1.0
    ) -> None:
        if not math.isfinite(amount) or amount < 0:
            raise ValueError("counter increment must be finite and non-negative")
        normalized_labels = _validate_labels(labels or {})
        with self._lock:
            if name in self._histogram_help:
                raise ValueError(f"metric {name!r} is already registered as a histogram")
            key = (name, normalized_labels)
            self._counters[key] = self._counters.get(key, 0.0) + amount
            self._counter_help.setdefault(name, f"Counter {name}")

    def observe(self, name: str, value: float, labels: dict[str, str] | None = None) -> None:
        if not math.isfinite(value) or value < 0:
            raise ValueError("histogram observation must be finite and non-negative")
        normalized_labels = _validate_labels(labels or {})
        with self._lock:
            if name in self._counter_help:
                raise ValueError(f"metric {name!r} is already registered as a counter")
            key = (name, normalized_labels)
            histogram = self._histograms.setdefault(key, _Histogram())
            histogram.count += 1
            histogram.total += value
            for upper_bound in HISTOGRAM_BUCKETS:
                if value <= upper_bound:
                    histogram.buckets[upper_bound] += 1
            self._histogram_help.setdefault(name, f"Histogram {name}")

    def render_prometheus(self) -> str:
        lines: list[str] = []
        with self._lock:
            for name in sorted(self._counter_help):
                lines.append(f"# HELP {name} {self._counter_help[name]}")
                lines.append(f"# TYPE {name} counter")
                for (metric_name, labels), value in sorted(self._counters.items()):
                    if metric_name != name:
                        continue
                    lines.append(f"{metric_name}{self._format_labels(labels)} {value:g}")
            for name in sorted(self._histogram_help):
                lines.append(f"# HELP {name} {self._histogram_help[name]}")
                lines.append(f"# TYPE {name} histogram")
                for (metric_name, labels), histogram in sorted(self._histograms.items()):
                    if metric_name != name:
                        continue
                    for upper_bound in HISTOGRAM_BUCKETS:
                        labels_with_le = (*labels, ("le", f"{upper_bound:g}"))
                        lines.append(
                            f"{metric_name}_bucket{self._format_labels(labels_with_le)} "
                            f"{histogram.buckets[upper_bound]}"
                        )
                    lines.append(
                        f"{metric_name}_bucket{self._format_labels((*labels, ('le', '+Inf')))} "
                        f"{histogram.count}"
                    )
                    lines.append(
                        f"{metric_name}_sum{self._format_labels(labels)} {histogram.total:g}"
                    )
                    lines.append(
                        f"{metric_name}_count{self._format_labels(labels)} {histogram.count}"
                    )
        return "\n".join(lines) + ("\n" if lines else "")

    @staticmethod
    def _format_labels(labels: tuple[tuple[str, str], ...]) -> str:
        if not labels:
            return ""
        escaped = []
        for key, value in labels:
            escaped_value = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
            escaped.append(f'{key}="{escaped_value}"')
        return "{" + ",".join(escaped) + "}"
