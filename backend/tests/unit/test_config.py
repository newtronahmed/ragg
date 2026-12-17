"""Unit tests for Settings and its production safety guard."""

from pathlib import Path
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
    assert settings.minio_secure is False
    assert settings.postgres_port == 55432
    assert settings.max_upload_bytes == 25 * 1024 * 1024
    assert settings.min_extractable_text_chars == 20
    assert settings.chunk_target_tokens == 400
    assert settings.chunk_overlap_ratio == 0.15
    assert settings.embedding_max_tokens == 512
    assert settings.bge_model_id == "BAAI/bge-small-en-v1.5"
    assert settings.bge_model_revision == "aa8f8b060edb00e03bfdd08813a2949946c8ba55"
    assert settings.gliner_model_id == "onnx-community/gliner_small-v2.1"
    assert settings.gliner_model_revision == "8142fb00740ccea973e64b1272949ff48653df5e"
    assert (
        settings.model_cache_dir
        == (Path(__file__).resolve().parents[3] / "backend/.cache/models").resolve()
    )
    assert settings.celery_broker_url is None
    assert settings.celery_visibility_timeout_seconds == 3600
    assert settings.worker_task_max_retries == 3
    assert settings.worker_task_retry_backoff_seconds == 30
    assert settings.worker_concurrency == 2
    assert settings.worker_onnx_threads == 1
    assert settings.delete_sweep_after_seconds == 300
    assert settings.delete_sweep_limit == 100
    assert settings.delete_sweep_interval_seconds == 60
    assert settings.groq_api_key is None


def test_database_url_encodes_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings(monkeypatch)
    assert settings.database_url == (
        "postgresql+asyncpg://rag_app:p%40ss%20word%2B%2F%3D@127.0.0.1:55432/hybrid_rag_db"
    )
    assert settings.sync_database_url == (
        "postgresql+psycopg://rag_app:p%40ss%20word%2B%2F%3D@127.0.0.1:55432/hybrid_rag_db"
    )


def test_broker_url_derived_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings(monkeypatch)
    assert settings.broker_url == "redis://:redis-secret@127.0.0.1:56379/0"

    overridden = make_settings(
        monkeypatch, CELERY_BROKER_URL="redis://:other%2Fsecret@redis.example:6380/1"
    )
    assert overridden.broker_url == "redis://:other%2Fsecret@redis.example:6380/1"
    assert overridden.celery_broker_url is not None
    assert "other%2Fsecret" not in repr(overridden.celery_broker_url)
    assert "other%2Fsecret" not in repr(overridden)

    blank = make_settings(monkeypatch, CELERY_BROKER_URL="   ")
    assert blank.celery_broker_url is None
    assert blank.broker_url == "redis://:redis-secret@127.0.0.1:56379/0"

    encoded = make_settings(monkeypatch, REDIS_PASSWORD="r@dis pass+/=")
    assert encoded.broker_url == "redis://:r%40dis%20pass%2B%2F%3D@127.0.0.1:56379/0"


def test_chunking_and_embedding_bounds_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    for overlap in ("1", "1.5", "-0.1", "nan", "inf"):
        with pytest.raises(ValidationError):
            make_settings(monkeypatch, CHUNK_OVERLAP_RATIO=overlap)
    with pytest.raises(ValidationError):
        make_settings(monkeypatch, EMBEDDING_MAX_TOKENS="513")
    with pytest.raises(ValidationError):
        make_settings(monkeypatch, EMBEDDING_MAX_TOKENS="0")
    with pytest.raises(ValidationError):
        make_settings(monkeypatch, CHUNK_TARGET_TOKENS="0")


def test_chunk_target_must_not_exceed_embedding_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValidationError, match="CHUNK_TARGET_TOKENS must not exceed"):
        make_settings(monkeypatch, CHUNK_TARGET_TOKENS="1000", EMBEDDING_MAX_TOKENS="512")
    assert (
        make_settings(
            monkeypatch, CHUNK_TARGET_TOKENS="512", EMBEDDING_MAX_TOKENS="512"
        ).chunk_target_tokens
        == 512
    )


def test_non_positive_limits_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "MAX_UPLOAD_BYTES",
        "MIN_EXTRACTABLE_TEXT_CHARS",
        "CHUNK_TARGET_TOKENS",
        "CELERY_VISIBILITY_TIMEOUT_SECONDS",
        "WORKER_TASK_RETRY_BACKOFF_SECONDS",
        "WORKER_CONCURRENCY",
        "WORKER_ONNX_THREADS",
        "DELETE_SWEEP_AFTER_SECONDS",
        "DELETE_SWEEP_LIMIT",
        "DELETE_SWEEP_INTERVAL_SECONDS",
    ):
        for bad_value in ("0", "-1"):
            with pytest.raises(ValidationError):
                make_settings(monkeypatch, **{key: bad_value})
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(ValidationError):
        make_settings(monkeypatch, WORKER_TASK_MAX_RETRIES="-1")
    assert make_settings(monkeypatch, WORKER_TASK_MAX_RETRIES="0").worker_task_max_retries == 0


def test_model_identifiers_reject_blanks(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "BGE_MODEL_ID",
        "BGE_MODEL_REVISION",
        "GLINER_MODEL_ID",
        "GLINER_MODEL_REVISION",
    ):
        with pytest.raises(ValidationError):
            make_settings(monkeypatch, **{key: "   "})


def test_minio_secure_and_cache_path_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings(
        monkeypatch, MINIO_SECURE="true", MODEL_CACHE_DIR="/var/cache/ragg-models"
    )
    assert settings.minio_secure is True
    assert settings.model_cache_dir == Path("/var/cache/ragg-models")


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
