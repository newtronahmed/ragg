"""Integration tests for pooled connection tenant-context hygiene."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.db import tenant_transaction
from tests.integration.conftest import IntegrationConfig, TenantFactory


async def test_pooled_connection_does_not_leak_tenant_context(
    config: IntegrationConfig, tenant_factory: TenantFactory
) -> None:
    tenant_id, _ = await tenant_factory()
    engine = create_async_engine(config.settings.database_url, pool_size=1, max_overflow=0)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            async with tenant_transaction(session, tenant_id):
                inside = await session.scalar(text("SELECT current_setting('app.tenant_id', true)"))
                backend_pid = await session.scalar(text("SELECT pg_backend_pid()"))
                assert str(inside) == str(tenant_id)
            after_commit = await session.scalar(
                text("SELECT current_setting('app.tenant_id', true)")
            )
            assert after_commit in (None, "")

        async with session_factory() as next_session:
            pid_after = await next_session.scalar(text("SELECT pg_backend_pid()"))
            leaked = await next_session.scalar(
                text("SELECT current_setting('app.tenant_id', true)")
            )
            assert pid_after == backend_pid
            assert leaked in (None, "")
            count = await next_session.scalar(text("SELECT count(*) FROM public.documents"))
            assert count == 0

        async with session_factory() as rollback_session:
            with pytest.raises(RuntimeError, match="boom"):
                async with tenant_transaction(rollback_session, tenant_id):
                    inside = await rollback_session.scalar(
                        text("SELECT current_setting('app.tenant_id', true)")
                    )
                    assert str(inside) == str(tenant_id)
                    raise RuntimeError("boom")
            after_rollback = await rollback_session.scalar(
                text("SELECT current_setting('app.tenant_id', true)")
            )
            assert after_rollback in (None, "")
    finally:
        await engine.dispose()
