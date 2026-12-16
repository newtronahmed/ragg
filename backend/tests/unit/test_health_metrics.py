"""Contract tests for /health invariant wiring and /metrics output."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.services.invariants import Violation


def base_env() -> dict[str, str]:
    return {
        "ENV": "development",
        "EVAL_LOG_QUERIES": "false",
        "POSTGRES_DB": "hybrid_rag_db",
        "RAG_APP_DB_USER": "rag_app",
        "RAG_APP_DB_PASSWORD": "local-password",
        "REDIS_PASSWORD": "redis-secret",
        "MINIO_ENDPOINT": "127.0.0.1:59000",
        "MINIO_ROOT_USER": "minio_admin",
        "MINIO_ROOT_PASSWORD": "minio-secret",
    }


def make_settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    for key, value in base_env().items():
        monkeypatch.setenv(key, value)
    return Settings(_env_file=None)  # type: ignore[call-arg]


def test_health_returns_200_when_invariants_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app(settings=make_settings(monkeypatch))

    async def healthy(connection: Any) -> list[Violation]:
        return []

    monkeypatch.setattr("app.api.health.check_invariants", healthy)
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize(
    "violation",
    [
        Violation("role_superuser", "connected role is a superuser"),
        Violation("partition_missing", "tenant 111... missing partition"),
    ],
)
def test_health_returns_503_with_safe_violation_codes(
    monkeypatch: pytest.MonkeyPatch, violation: Violation
) -> None:
    app = create_app(settings=make_settings(monkeypatch))

    async def unhealthy(connection: Any) -> list[Violation]:
        return [violation]

    monkeypatch.setattr("app.api.health.check_invariants", unhealthy)
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 503
    body = response.json()
    assert body == {"status": "unhealthy", "violations": [{"code": violation.code}]}
    assert violation.message not in response.text


def test_metrics_exposes_bounded_label_prometheus_series(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app(settings=make_settings(monkeypatch))

    async def healthy(connection: Any) -> list[Violation]:
        return []

    monkeypatch.setattr("app.api.health.check_invariants", healthy)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        response = client.get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    text = response.text
    assert "# TYPE http_requests_total counter" in text
    assert 'http_requests_total{endpoint="/health",method="GET",status_class="2xx"} 1' in text
    assert "# TYPE http_request_duration_ms histogram" in text
    assert 'http_request_duration_ms_bucket{endpoint="/health",method="GET",le="' in text
    for forbidden in ("tenant_id=", "request_id=", "document_id=", "api_key_id="):
        assert forbidden not in text
