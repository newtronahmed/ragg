"""Async database engine/session factory and transaction-local tenant context."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings

TENANT_CONTEXT_SQL = text("SELECT set_config('app.tenant_id', :tenant_id, true)")


def normalize_tenant_id(tenant_id: uuid.UUID | str | None) -> str:
    """Validate and canonicalize a tenant id; never allow an empty context."""
    if tenant_id is None or not str(tenant_id).strip():
        raise ValueError("tenant_id is required for tenant-scoped operations")
    try:
        return str(uuid.UUID(str(tenant_id)))
    except ValueError as exc:
        raise ValueError("tenant_id must be a valid UUID") from exc


def create_engine(settings: Settings) -> AsyncEngine:
    """Create an async engine using the runtime rag_app database URL."""
    return create_async_engine(
        settings.database_url,
        pool_size=20,
        max_overflow=10,
        pool_pre_ping=True,
    )


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@asynccontextmanager
async def tenant_transaction(
    session: AsyncSession, tenant_id: uuid.UUID | str | None
) -> AsyncIterator[AsyncSession]:
    """Open one transaction, bind tenant context locally, and yield the session.

    `set_config(..., true)` is transaction-local and executes inside the same
    transaction as the caller's tenant-scoped queries. Exceptions roll back the
    transaction and clear the setting.
    """
    normalized_tenant_id = normalize_tenant_id(tenant_id)
    async with session.begin():
        await session.execute(TENANT_CONTEXT_SQL, {"tenant_id": normalized_tenant_id})
        yield session


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding a request-scoped AsyncSession from app state."""
    session_factory: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    async with session_factory() as session:
        yield session
