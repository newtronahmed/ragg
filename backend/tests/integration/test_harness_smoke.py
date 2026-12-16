"""Harness smoke test proving pinned stack, migrations, and app role connectivity."""

from __future__ import annotations


async def test_pinned_stack_and_migrations_are_available(connect) -> None:
    app = await connect("app")
    migrator = await connect("migrator")
    version = await app.fetchval("SELECT version()")
    alembic_version = await migrator.fetchval("SELECT version_num FROM public.alembic_version")
    assert isinstance(version, str) and "PostgreSQL" in version
    assert alembic_version == "0002_provisioning_functions"
    assert await app.fetchval("SELECT 1") == 1
