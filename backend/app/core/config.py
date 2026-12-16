"""Application configuration loaded from environment variables."""

from typing import Any, Literal
from urllib.parse import quote

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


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

    groq_api_key: SecretStr | None = None

    @field_validator("env", mode="before")
    @classmethod
    def normalize_env(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("ENV must be a string")
        return value.strip().lower()

    @field_validator("groq_api_key", mode="before")
    @classmethod
    def normalize_optional_groq_key(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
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
        return self

    @property
    def database_url(self) -> str:
        """SQLAlchemy async URL for the tenant-scoped runtime role (rag_app).

        Userinfo uses RFC 3986 percent-encoding (`quote`, not `quote_plus`):
        spaces become %20, never literal '+' (asyncpg does not decode '+').
        """
        user = quote(self.rag_app_db_user, safe="")
        password = quote(self.rag_app_db_password.get_secret_value(), safe="")
        return (
            f"postgresql+asyncpg://{user}:{password}@"
            f"{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )
