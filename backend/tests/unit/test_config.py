"""Unit tests for Settings and its production safety guard."""

from typing import Any

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def base_env() -> dict[str, str]:
    return {
        "ENV": "development",
        "EVAL_LOG_QUERIES": "false",
        "POSTGRES_DB": "hybrid_rag_db",
        "RAG_APP_DB_USER": "rag_app",
        "RAG_APP_DB_PASSWORD": "p@ss word+/=",
        "REDIS_PASSWORD": "redis-secret",
        "MINIO_ENDPOINT": "127.0.0.1:59000",
        "MINIO_ROOT_USER": "minio_admin",
        "MINIO_ROOT_PASSWORD": "minio-secret",
    }


def make_settings(monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> Settings:
    env = base_env()
    env.update(overrides)
    for key, value in env.items():
        monkeypatch.setenv(key, str(value))
    return Settings(_env_file=None)  # type: ignore[call-arg]


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings(monkeypatch)
    assert settings.env == "development"
    assert settings.eval_log_queries is False
    assert settings.minio_bucket == "documents"
    assert settings.postgres_port == 55432
    assert settings.groq_api_key is None


def test_database_url_encodes_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings(monkeypatch)
    assert settings.database_url == (
        "postgresql+asyncpg://rag_app:p%40ss%20word%2B%2F%3D@127.0.0.1:55432/hybrid_rag_db"
    )


def test_eval_log_queries_accepts_true_outside_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = make_settings(monkeypatch, EVAL_LOG_QUERIES="true")
    assert settings.eval_log_queries is True


def test_eval_log_queries_rejects_invalid_values(monkeypatch: pytest.MonkeyPatch) -> None:
    for value in ("yes", "1", "enabled", ""):
        with pytest.raises(ValidationError):
            make_settings(monkeypatch, EVAL_LOG_QUERIES=value)


def test_production_rejects_query_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValidationError, match="EVAL_LOG_QUERIES must be false"):
        make_settings(monkeypatch, ENV="production", EVAL_LOG_QUERIES="true")


def test_missing_required_env_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    for missing in (
        "POSTGRES_DB",
        "RAG_APP_DB_USER",
        "RAG_APP_DB_PASSWORD",
        "REDIS_PASSWORD",
        "MINIO_ENDPOINT",
        "MINIO_ROOT_USER",
        "MINIO_ROOT_PASSWORD",
    ):
        env = base_env()
        env.pop(missing)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        monkeypatch.delenv(missing, raising=False)
        with pytest.raises(ValidationError):
            Settings(_env_file=None)  # type: ignore[call-arg]


def test_blank_groq_key_normalizes_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings(monkeypatch, GROQ_API_KEY="   ")
    assert settings.groq_api_key is None


def test_invalid_env_value_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValidationError):
        make_settings(monkeypatch, ENV="prod")


def test_env_value_is_case_insensitive(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings(monkeypatch, ENV="PRODUCTION")
    assert settings.env == "production"
    with pytest.raises(ValidationError, match="EVAL_LOG_QUERIES must be false"):
        make_settings(monkeypatch, ENV="PRODUCTION", EVAL_LOG_QUERIES="true")
