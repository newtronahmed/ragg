"""Application configuration loaded from environment variables."""

from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.ingestion.model_config import (
    BGE_MODEL_ID,
    BGE_MODEL_REVISION,
    GLINER_MODEL_ID,
    GLINER_MODEL_REVISION,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    """Typed runtime settings with production safety guards."""

    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    env: Literal["development", "test", "production"] = "development"
    eval_log_queries: bool = False

    postgres_host: str = "127.0.0.1"
    postgres_port: int = 55432
    postgres_db: str
    rag_app_db_user: str
    rag_app_db_password: SecretStr

    redis_host: str = "127.0.0.1"
    redis_port: int = 56379
    redis_password: SecretStr

    minio_endpoint: str
    minio_root_user: str
    minio_root_password: SecretStr
    minio_bucket: str = "documents"
    minio_secure: bool = False

    max_upload_bytes: int = 25 * 1024 * 1024
    min_extractable_text_chars: int = 20
    chunk_target_tokens: int = 400
    chunk_overlap_ratio: float = 0.15
    embedding_max_tokens: int = 512

    # BGE_MODEL_REVISION is the FastEmbed ONNX mirror repo commit
    # (Qdrant/bge-small-en-v1.5-onnx-Q); wrappers must resolve snapshot by
    # repo+revision + specific_model_path rather than relying on FastEmbed's
    # default latest-revision resolution.
    bge_model_id: str = BGE_MODEL_ID
    bge_model_revision: str = BGE_MODEL_REVISION
    gliner_model_id: str = GLINER_MODEL_ID
    gliner_model_revision: str = GLINER_MODEL_REVISION
    model_cache_dir: Path = Path("backend/.cache/models")

    celery_broker_url: SecretStr | None = None
    celery_visibility_timeout_seconds: int = 3600
    worker_task_max_retries: int = 3
    worker_task_retry_backoff_seconds: int = 30
    worker_concurrency: int = 2
    worker_onnx_threads: int = 1

    delete_sweep_after_seconds: int = 300
    delete_sweep_limit: int = 100
    delete_sweep_interval_seconds: int = 60

    groq_api_key: SecretStr | None = None

    @field_validator("env", mode="before")
    @classmethod
    def normalize_env(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("ENV must be a string")
        return value.strip().lower()

    @field_validator("groq_api_key", "celery_broker_url", mode="before")
    @classmethod
    def normalize_optional_secret(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator(
        "bge_model_id",
        "bge_model_revision",
        "gliner_model_id",
        "gliner_model_revision",
    )
    @classmethod
    def validate_non_empty_model_identifier(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("model identifier/revision must not be blank")
        return normalized

    @field_validator(
        "max_upload_bytes",
        "min_extractable_text_chars",
        "chunk_target_tokens",
        "embedding_max_tokens",
        "celery_visibility_timeout_seconds",
        "worker_task_retry_backoff_seconds",
        "worker_concurrency",
        "worker_onnx_threads",
        "delete_sweep_after_seconds",
        "delete_sweep_limit",
        "delete_sweep_interval_seconds",
    )
    @classmethod
    def validate_positive_limits(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("limit must be greater than zero")
        return value

    @field_validator("worker_task_max_retries")
    @classmethod
    def validate_max_retries(cls, value: int) -> int:
        if value < 0:
            raise ValueError("worker_task_max_retries must be non-negative")
        return value

    @field_validator("embedding_max_tokens")
    @classmethod
    def validate_embedding_token_limit(cls, value: int) -> int:
        if value > 512:
            raise ValueError("embedding_max_tokens must not exceed 512")
        return value

    @field_validator("model_cache_dir")
    @classmethod
    def resolve_model_cache_dir(cls, value: Path) -> Path:
        """Resolve relative cache paths against the repository root, not cwd."""
        if not value.is_absolute():
            return (REPO_ROOT / value).resolve()
        return value

    @field_validator("chunk_overlap_ratio")
    @classmethod
    def validate_overlap_ratio(cls, value: float) -> float:
        if not 0.0 <= value < 1.0:
            raise ValueError("chunk_overlap_ratio must be >= 0 and < 1")
        return value

    @field_validator("eval_log_queries", mode="before")
    @classmethod
    def validate_eval_log_queries(cls, value: Any) -> bool:
        """Accept only explicit boolean words, not truthy/falsy substitutes."""
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized == "true":
                return True
            if normalized == "false":
                return False
        raise ValueError("EVAL_LOG_QUERIES must be 'true' or 'false'")

    @model_validator(mode="after")
    def reject_unsafe_production_config(self) -> "Settings":
        if self.env == "production" and self.eval_log_queries:
            raise ValueError("EVAL_LOG_QUERIES must be false when ENV=production")
        if self.chunk_target_tokens > self.embedding_max_tokens:
            raise ValueError("CHUNK_TARGET_TOKENS must not exceed EMBEDDING_MAX_TOKENS")
        return self

    @property
    def database_url(self) -> str:
        """SQLAlchemy async URL for the tenant-scoped runtime role (rag_app).

        Userinfo uses RFC 3986 percent-encoding (`quote`, not `quote_plus`):
        spaces become %20, never literal '+' (asyncpg does not decode '+').
        """
        return self._database_url("postgresql+asyncpg")

    @property
    def sync_database_url(self) -> str:
        """Synchronous SQLAlchemy URL for worker processes (psycopg)."""
        return self._database_url("postgresql+psycopg")

    def _database_url(self, driver: str) -> str:
        user = quote(self.rag_app_db_user, safe="")
        password = quote(self.rag_app_db_password.get_secret_value(), safe="")
        return (
            f"{driver}://{user}:{password}@"
            f"{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def broker_url(self) -> str:
        """Celery broker URL, explicit override or derived from Redis settings."""
        if self.celery_broker_url:
            return self.celery_broker_url.get_secret_value()
        password = quote(self.redis_password.get_secret_value(), safe="")
        return f"redis://:{password}@{self.redis_host}:{self.redis_port}/0"
