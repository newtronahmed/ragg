"""Contract tests for FastAPI app factory, /me auth, logging, and startup guard."""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.auth.principal import AuthPrincipal, get_current_principal, hash_api_key
from app.core.config import Settings
from app.core.db import get_session
from app.main import _normalize_endpoint, create_app

RAW_KEY = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90"
TENANT_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
KEY_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")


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


def make_settings(monkeypatch: pytest.MonkeyPatch, **overrides: str) -> Settings:
    env = base_env()
    env.update(overrides)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return Settings(_env_file=None)  # type: ignore[call-arg]


class FakeResult:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def mappings(self) -> FakeResult:
        return self

    def first(self) -> dict[str, Any] | None:
        return self._row


class FakeTransaction:
    async def __aenter__(self) -> FakeTransaction:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None


class FakeAuthSession:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self.row = row
        self.lookup_hash: str | None = None

    def begin(self) -> FakeTransaction:
        return FakeTransaction()

    async def execute(self, statement: Any, params: dict[str, str] | None = None) -> FakeResult:
        query = str(statement)
        params = params or {}
        if "set_config('app.lookup_key_hash'" in query:
            self.lookup_hash = params["lookup_hash"]
            return FakeResult(None)
        if "FROM public.api_keys WHERE key_hash" in query:
            if (
                self.lookup_hash is not None
                and self.row is not None
                and self.lookup_hash == params["key_hash"]
                and self.row.get("key_hash") == params["key_hash"]
            ):
                return FakeResult(self.row)
            return FakeResult(None)
        if "set_config('app.tenant_id'" in query or "UPDATE public.api_keys" in query:
            return FakeResult(None)
        raise AssertionError(f"unexpected query: {query}")


def fake_row(revoked: bool = False) -> dict[str, Any]:
    return {
        "id": KEY_ID,
        "tenant_id": TENANT_ID,
        "key_prefix": RAW_KEY[:8],
        "key_hash": hash_api_key(RAW_KEY),
        "revoked_at": datetime.now(UTC) if revoked else None,
    }


def test_me_returns_principal_metadata_and_logs_without_secrets(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app(settings=make_settings(monkeypatch))
    session = FakeAuthSession(fake_row())

    async def override_session() -> AsyncIterator[FakeAuthSession]:
        yield session

    app.dependency_overrides[get_session] = override_session  # type: ignore[assignment]
    with caplog.at_level(logging.INFO, logger="app.api"):
        with TestClient(app) as client:
            response = client.get("/me", headers={"Authorization": f"Bearer {RAW_KEY}"})

    assert response.status_code == 200
    payload = response.json()
    assert payload == {
        "tenant_id": str(TENANT_ID),
        "key_id": str(KEY_ID),
        "key_prefix": RAW_KEY[:8],
    }
    assert RAW_KEY not in response.text
    assert "api_key" not in payload
    assert response.headers.get("X-Request-ID")

    records = [record for record in caplog.records if record.name == "app.api"]
    assert records
    record = records[-1]
    assert record.request_id  # type: ignore[attr-defined]
    assert record.tenant_id == str(TENANT_ID)  # type: ignore[attr-defined]
    assert record.method == "GET"  # type: ignore[attr-defined]
    assert record.endpoint == "/me"  # type: ignore[attr-defined]
    assert record.status_class == "2xx"  # type: ignore[attr-defined]
    assert isinstance(record.latency_ms, (int, float))  # type: ignore[attr-defined]
    assert RAW_KEY not in str(record.__dict__)


def test_me_returns_401_for_missing_wrong_and_revoked_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app(settings=make_settings(monkeypatch))

    session = FakeAuthSession(fake_row())

    async def override_session() -> AsyncIterator[FakeAuthSession]:
        yield session

    app.dependency_overrides[get_session] = override_session  # type: ignore[assignment]
    with TestClient(app) as client:
        assert client.get("/me").status_code == 401
        assert client.get("/me", headers={"Authorization": "Basic abc"}).status_code == 401
        assert client.get("/me", headers={"Authorization": "Bearer " + "b" * 64}).status_code == 401

        session.row = fake_row(revoked=True)
        response = client.get("/me", headers={"Authorization": f"Bearer {RAW_KEY}"})
        assert response.status_code == 401
        assert RAW_KEY not in response.text


def test_overridden_principal_dependency_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app(settings=make_settings(monkeypatch))
    principal = AuthPrincipal(tenant_id=TENANT_ID, key_id=KEY_ID, key_prefix=RAW_KEY[:8])

    async def fake_principal(request: Request) -> AuthPrincipal:
        request.state.tenant_id = str(principal.tenant_id)
        return principal

    app.dependency_overrides[get_current_principal] = fake_principal
    with TestClient(app) as client:
        response = client.get("/me")
    assert response.status_code == 200
    assert response.json()["tenant_id"] == str(TENANT_ID)


def test_normalize_endpoint_uses_route_template_for_parameterized_paths() -> None:
    class FakeRequest:
        scope = {"route": type("Route", (), {"path": "/documents/{id}"})()}
        url = type("Url", (), {"path": "/documents/12345678-1234-1234-1234-123456789012"})()

    assert _normalize_endpoint(FakeRequest()) == "/documents/{id}"  # type: ignore[arg-type]


def test_app_factory_rejects_unsafe_production_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_env_for_test = base_env()
    base_env_for_test.update({"ENV": "production", "EVAL_LOG_QUERIES": "true"})
    for key, value in base_env_for_test.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ValidationError, match="EVAL_LOG_QUERIES must be false"):
        create_app()
