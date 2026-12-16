"""Integration tests for RLS isolation as app and forced-RLS owner roles."""

from __future__ import annotations

import uuid

import asyncpg

from tests.integration.conftest import RoleConnector, TenantFactory

TENANT_COLUMNS = {
    "tenants": "id",
    "api_keys": "tenant_id",
    "audit_events": "tenant_id",
    "documents": "tenant_id",
    "document_attempts": "tenant_id",
    "document_chunks": "tenant_id",
    "chunk_entities": "tenant_id",
}


async def _seed_tenant_data(admin: asyncpg.Connection, tenant_id: uuid.UUID) -> None:
    document_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO public.documents (id, tenant_id, document_name, content_sha256) "
        "VALUES ($1, $2, 'seed.pdf', $3)",
        document_id,
        tenant_id,
        "a" * 64,
    )
    await admin.execute(
        "INSERT INTO public.document_attempts (id, tenant_id, document_id, status) "
        "VALUES ($1, $2, $3, 'succeeded')",
        uuid.uuid4(),
        tenant_id,
        document_id,
    )
    chunk_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO public.document_chunks "
        "(id, tenant_id, document_id, document_name, page_number, "
        "content, embedding_text, embedding) "
        "VALUES ($1, $2, $3, 'seed.pdf', 1, 'seed content', 'seed embedding', "
        "array_fill(0.01::real, ARRAY[384])::vector)",
        chunk_id,
        tenant_id,
        document_id,
    )
    await admin.execute(
        "INSERT INTO public.chunk_entities "
        "(id, chunk_id, tenant_id, type, raw_text, normalized, start_offset, end_offset) "
        "VALUES ($1, $2, $3, 'ORG', 'Seed Org', '{\"name\":\"Seed Org\"}'::jsonb, 0, 8)",
        uuid.uuid4(),
        chunk_id,
        tenant_id,
    )


async def test_tenant_a_context_sees_only_tenant_a_rows_and_unset_sees_none(
    connect: RoleConnector, tenant_factory: TenantFactory
) -> None:
    admin = await connect("admin")
    app = await connect("app")
    tenant_a, _ = await tenant_factory()
    tenant_b, _ = await tenant_factory()
    await _seed_tenant_data(admin, tenant_a)
    await _seed_tenant_data(admin, tenant_b)

    async with app.transaction():
        await app.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant_a))
        for table, column in TENANT_COLUMNS.items():
            rows = await app.fetch(f"SELECT {column} AS value FROM public.{table}")
            values = {row["value"] for row in rows}
            assert values == {tenant_a}, f"{table} leaked across tenants: {values}"
            assert tenant_b not in values

    async with app.transaction():
        for table in TENANT_COLUMNS:
            count = await app.fetchval(f"SELECT count(*) FROM public.{table}")
            assert count == 0, f"{table} returned rows without tenant context"


async def test_non_superuser_owner_is_also_subject_to_forced_rls(
    connect: RoleConnector, tenant_factory: TenantFactory
) -> None:
    admin = await connect("admin")
    migrator = await connect("migrator")
    tenant_a, _ = await tenant_factory()
    tenant_b, _ = await tenant_factory()
    await _seed_tenant_data(admin, tenant_a)
    await _seed_tenant_data(admin, tenant_b)

    role_row = await migrator.fetchrow(
        "SELECT current_user AS role, rolsuper, rolbypassrls "
        "FROM pg_roles WHERE rolname=current_user"
    )
    assert role_row["role"] == "rag_migrator"
    assert role_row["rolsuper"] is False
    assert role_row["rolbypassrls"] is False

    async with migrator.transaction():
        for table in TENANT_COLUMNS:
            count = await migrator.fetchval(f"SELECT count(*) FROM public.{table}")
            assert count == 0, f"{table} returned rows without context for forced-RLS owner"

    async with migrator.transaction():
        await migrator.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant_b))
        for table, column in TENANT_COLUMNS.items():
            rows = await migrator.fetch(f"SELECT {column} AS value FROM public.{table}")
            values = {row["value"] for row in rows}
            assert values == {tenant_b}, f"{table} leaked for forced-RLS owner: {values}"
