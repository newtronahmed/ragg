"""Unit tests for bounded-label metrics registry."""

import pytest

from app.observability.metrics import MetricsRegistry


def test_counter_and_histogram_render_prometheus_text() -> None:
    registry = MetricsRegistry()
    registry.increment(
        "http_requests_total", {"endpoint": "/health", "method": "GET", "outcome": "success"}
    )
    registry.observe("http_request_duration_ms", 42.0, {"endpoint": "/health", "method": "GET"})

    text = registry.render_prometheus()

    assert "# TYPE http_requests_total counter" in text
    assert 'http_requests_total{endpoint="/health",method="GET",outcome="success"} 1' in text
    assert "# TYPE http_request_duration_ms histogram" in text
    assert 'http_request_duration_ms_bucket{endpoint="/health",method="GET",le="50"} 1' in text
    assert 'http_request_duration_ms_count{endpoint="/health",method="GET"} 1' in text


@pytest.mark.parametrize(
    "labels",
    [
        {"tenant_id": "tenant-a"},
        {"request_id": "req-1"},
        {"document_id": "doc-1"},
        {"api_key_id": "key-1"},
        {"outcome": "unbounded-" + ("x" * 50)},
        {"endpoint": "/documents/12345"},
    ],
)
def test_forbidden_or_unbounded_labels_rejected(labels: dict[str, str]) -> None:
    registry = MetricsRegistry()
    with pytest.raises(ValueError):
        registry.increment("requests_total", labels)


def test_forbidden_labels_rejected_for_histograms() -> None:
    registry = MetricsRegistry()
    with pytest.raises(ValueError):
        registry.observe("latency_ms", 10.0, {"tenant_id": "tenant-a"})


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), -1.0])
def test_non_finite_or_negative_metric_values_rejected(value: float) -> None:
    registry = MetricsRegistry()
    with pytest.raises(ValueError):
        registry.increment("requests_total", amount=value)
    with pytest.raises(ValueError):
        registry.observe("latency_ms", value)


def test_metric_name_cannot_mix_counter_and_histogram() -> None:
    registry = MetricsRegistry()
    registry.increment("requests")
    with pytest.raises(ValueError, match="already registered as a counter"):
        registry.observe("requests", 10.0)
    registry.observe("latency_ms", 10.0)
    with pytest.raises(ValueError, match="already registered as a histogram"):
        registry.increment("latency_ms")
