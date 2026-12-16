"""Alembic environment using asyncpg and the dedicated migration role."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from urllib.parse import quote

from alembic import context
from dotenv import load_dotenv
from sqlalchemy import Connection, pool, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.models import Base

config = context.config
target_metadata = Base.metadata

ROOT_DIR = Path(__file__).resolve().parents[2]
load_dotenv(ROOT_DIR / ".env", override=False)


def migration_database_url() -> str:
    """Build the migration URL from RAG_MIGRATOR_* settings, never superuser."""
    override = os.getenv("MIGRATION_DATABASE_URL")
    if override:
        return override
    required = ("RAG_MIGRATOR_DB_USER", "RAG_MIGRATOR_DB_PASSWORD", "POSTGRES_DB")
    missing = [name for name in required if not os.getenv(name)]
    if missing:
        raise RuntimeError(
            f"Missing migration database environment variables: {', '.join(missing)}"
        )
    user = quote(os.environ["RAG_MIGRATOR_DB_USER"], safe="")
    password = quote(os.environ["RAG_MIGRATOR_DB_PASSWORD"], safe="")
    host = os.getenv("POSTGRES_HOST", "127.0.0.1")
    port = os.getenv("POSTGRES_PORT", "55432")
    db = os.environ["POSTGRES_DB"]
    return f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{db}"


def run_migrations_offline() -> None:
    context.configure(
        url=migration_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def verify_migration_role(connection: Connection) -> None:
    row = connection.execute(
        text(
            "SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
        )
    ).one()
    current_user, is_super, has_bypass = row[0], row[1], row[2]
    if current_user != "rag_migrator" or is_super or has_bypass:
        raise RuntimeError(
            "Migrations must run as non-superuser rag_migrator without BYPASSRLS; "
            f"connected as {current_user!r} (super={is_super}, bypassrls={has_bypass})"
        )


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    engine = create_async_engine(migration_database_url(), poolclass=pool.NullPool)
    try:
        # engine.begin() owns the outer transaction so verification + DDL commit
        # atomically; a bare connect() with a pre-migration role SELECT would
        # autobegin and cause context.begin_transaction() to roll back on close.
        async with engine.begin() as connection:
            await connection.run_sync(verify_migration_role)
            await connection.run_sync(do_run_migrations)
    finally:
        await engine.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
