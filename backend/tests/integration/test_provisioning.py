"""Integration tests for provisioning lifecycle, rollback, RLS, and CLI smoke."""

from __future__ import annotations

import asyncio
import hashlib
import subprocess
import sys
import uuid

import asyncpg
import pytest

from tests.integration.conftest import RoleConnector, TenantFactory


async def _partition_to_regclass(admin: asyncpg.Connection, tenant_id: uuid.UUID) -> str | None:
    name = f"document_chunks_tenant_{tenant_id.hex}"
    return await admin.fetchval("SELECT to_regclass($1)::text", f"public.{name}")


async def test_provision_creates_partition_indexes_audit_and_key(
    connect: RoleConnector, tenant_factory: TenantFactory
) -> None:
    admin = await connect("admin")
    provisioner = await connect("provisioner")

    tenant_id, row = await tenant_factory()
    raw_key = row["plaintext_key"]
    key_length = len(raw_key) if isinstance(raw_key, str) else -1
    assert row["created"] is True
    assert row["tenant_id"] == tenant_id
    assert key_length == 64
    assert row["key_prefix"] == raw_key[:8]

    partition = await _partition_to_regclass(admin, tenant_id)
    assert partition is not None
    partition_name = f"document_chunks_tenant_{tenant_id.hex}"

    indexes = await admin.fetch(
        "SELECT indexdef FROM pg_indexes WHERE schemaname='public' AND tablename=$1",
        partition_name,
    )
    defs = [item["indexdef"] for item in indexes]
    assert any("USING hnsw" in defn for defn in defs)
    assert any("USING bm25" in defn for defn in defs)
    assert any("(tenant_id, document_id)" in defn for defn in defs)

    child_flags = await admin.fetchrow(
        "SELECT c.relowner::regrole::text AS owner, c.relrowsecurity, c.relforcerowsecurity "
        "FROM pg_class c WHERE c.relnamespace='public'::regnamespace AND c.relname=$1",
        partition_name,
    )
    assert child_flags["owner"] == "rag_provision_owner"
    assert child_flags["relrowsecurity"] is True
    assert child_flags["relforcerowsecurity"] is True
    policy = await admin.fetchval(
        "SELECT count(*) FROM pg_policies WHERE schemaname='public' AND tablename=$1 "
        "AND policyname='tenant_isolation'",
        partition_name,
    )
    assert policy == 1

    key_row = await admin.fetchrow(
        "SELECT key_hash, key_prefix FROM public.api_keys WHERE tenant_id=$1", tenant_id
    )
    assert key_row["key_hash"] == hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
    assert key_row["key_prefix"] == raw_key[:8]

    audit_metadata = await admin.fetchval(
        "SELECT COALESCE(string_agg(metadata::text, ' '), '') FROM public.audit_events "
        "WHERE tenant_id=$1",
        tenant_id,
    )
    assert raw_key not in audit_metadata
    assert (
        await admin.fetchval(
            "SELECT count(*) FROM public.audit_events WHERE tenant_id=$1 "
            "AND action='tenant.provisioned'",
            tenant_id,
        )
        == 1
    )

    noop = await provisioner.fetchrow(
        "SELECT tenant_id, key_id, key_prefix, plaintext_key, created "
        "FROM public.provision_tenant($1::uuid)",
        tenant_id,
    )
    assert noop["created"] is False
    assert noop["plaintext_key"] is None
    assert noop["key_id"] == row["key_id"]
    assert noop["key_prefix"] == row["key_prefix"]
    assert (
        await admin.fetchval("SELECT count(*) FROM public.api_keys WHERE tenant_id=$1", tenant_id)
        == 1
    )
    assert (
        await admin.fetchval(
            "SELECT count(*) FROM public.audit_events WHERE tenant_id=$1", tenant_id
        )
        == 1
    )


async def test_concurrent_provision_is_serialized_noop(connect: RoleConnector) -> None:
    admin = await connect("admin")
    provisioner_a = await connect("provisioner")
    provisioner_b = await connect("provisioner")
    tenant_id = uuid.uuid4()
    query = (
        "SELECT tenant_id, key_id, key_prefix, plaintext_key, created "
        "FROM public.provision_tenant($1::uuid)"
    )
    try:
        rows = await asyncio.gather(
            provisioner_a.fetchrow(query, tenant_id),
            provisioner_b.fetchrow(query, tenant_id),
        )
        assert sorted(row["created"] for row in rows) == [False, True]
        assert rows[0]["key_prefix"] == rows[1]["key_prefix"]
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM public.audit_events WHERE tenant_id=$1 "
                "AND action='tenant.provisioned'",
                tenant_id,
            )
            == 1
        )
        assert await _partition_to_regclass(admin, tenant_id) is not None
    finally:
        try:
            await provisioner_a.fetchrow("SELECT public.deprovision_tenant($1::uuid)", tenant_id)
        except Exception as exc:  # cleanup must never mask the assertion failure
            print(f"cleanup warning: deprovision failed: {type(exc).__name__}", file=sys.stderr)


async def test_induced_failure_rolls_back_all_changes(connect: RoleConnector) -> None:
    admin = await connect("admin")
    provisioner = await connect("provisioner")
    tenant_id = uuid.uuid4()
    trigger_name = f"test_fail_tenant_{tenant_id.hex[:12]}"
    function_name = f"test_fail_tenant_fn_{tenant_id.hex[:12]}"

    await admin.execute(
        f"""
        CREATE FUNCTION public.{function_name}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id = '{tenant_id}'::uuid THEN
                RAISE EXCEPTION 'induced provisioning failure';
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    await admin.execute(
        f"CREATE TRIGGER {trigger_name} BEFORE INSERT ON public.tenants "
        f"FOR EACH ROW EXECUTE FUNCTION public.{function_name}()"
    )
    try:
        with pytest.raises(asyncpg.RaiseError, match="induced provisioning failure"):
            await provisioner.fetchrow(
                "SELECT tenant_id, key_id, key_prefix, plaintext_key, created "
                "FROM public.provision_tenant($1::uuid)",
                tenant_id,
            )
        assert (
            await admin.fetchval("SELECT count(*) FROM public.tenants WHERE id=$1", tenant_id) == 0
        )
        assert await _partition_to_regclass(admin, tenant_id) is None
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM public.api_keys WHERE tenant_id=$1", tenant_id
            )
            == 0
        )
        assert (
            await admin.fetchval(
                "SELECT count(*) FROM public.audit_events WHERE tenant_id=$1", tenant_id
            )
            == 0
        )
    finally:
        await admin.execute(f"DROP TRIGGER IF EXISTS {trigger_name} ON public.tenants")
        await admin.execute(f"DROP FUNCTION IF EXISTS public.{function_name}()")


async def test_deprovision_drops_partition_revokes_keys_and_is_idempotent(
    connect: RoleConnector, tenant_factory: TenantFactory
) -> None:
    admin = await connect("admin")
    provisioner = await connect("provisioner")
    tenant_id, _ = await tenant_factory()

    await provisioner.fetchrow("SELECT public.deprovision_tenant($1::uuid)", tenant_id)
    assert await _partition_to_regclass(admin, tenant_id) is None
    tenant_row = await admin.fetchrow(
        "SELECT deprovisioned_at FROM public.tenants WHERE id=$1", tenant_id
    )
    assert tenant_row["deprovisioned_at"] is not None
    assert (
        await admin.fetchval(
            "SELECT count(*) FROM public.api_keys WHERE tenant_id=$1 AND revoked_at IS NULL",
            tenant_id,
        )
        == 0
    )
    audit_count = await admin.fetchval(
        "SELECT count(*) FROM public.audit_events WHERE tenant_id=$1 "
        "AND action='tenant.deprovisioned'",
        tenant_id,
    )
    assert audit_count == 1
    listed = await admin.fetch(
        "SELECT tenant_id FROM public.list_tenants_for_invariants() WHERE tenant_id=$1",
        tenant_id,
    )
    assert listed == []
    with pytest.raises(asyncpg.RaiseError, match="deprovisioned"):
        await provisioner.fetchrow("SELECT * FROM public.provision_tenant($1::uuid)", tenant_id)

    await provisioner.fetchrow("SELECT public.deprovision_tenant($1::uuid)", tenant_id)
    assert (
        await admin.fetchval(
            "SELECT count(*) FROM public.audit_events WHERE tenant_id=$1 "
            "AND action='tenant.deprovisioned'",
            tenant_id,
        )
        == 1
    )


async def test_unprovisioned_tenant_insert_and_direct_child_read_denied(
    connect: RoleConnector, tenant_factory: TenantFactory
) -> None:
    admin = await connect("admin")
    app = await connect("app")
    unprovisioned = uuid.uuid4()

    async with app.transaction():
        await app.execute("SELECT set_config('app.tenant_id', $1, true)", str(unprovisioned))
        with pytest.raises(asyncpg.PostgresError, match="no partition"):
            await app.execute(
                "INSERT INTO public.document_chunks "
                "(tenant_id, document_id, document_name, content, embedding_text, embedding) "
                "VALUES ($1, gen_random_uuid(), 'x', 'content', 'embedding', "
                "array_fill(0.01::real, ARRAY[384])::vector)",
                unprovisioned,
            )

    tenant_id, _ = await tenant_factory()
    partition_name = f"document_chunks_tenant_{tenant_id.hex}"
    assert await _partition_to_regclass(admin, tenant_id) is not None
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await app.fetchval(f'SELECT count(*) FROM public."{partition_name}"')


async def test_cli_provision_and_deprovision_smoke(connect: RoleConnector) -> None:
    admin = await connect("admin")
    tenant_id = uuid.uuid4()
    provision = subprocess.run(
        [sys.executable, "-m", "app.cli", "provision", "--tenant-id", str(tenant_id)],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        assert provision.returncode == 0, provision.stderr
        assert str(tenant_id) in provision.stdout
        key_lines = [
            line.split("=", 1)[1]
            for line in provision.stdout.splitlines()
            if line.startswith("api_key=")
        ]
        key_length = len(key_lines[0]) if len(key_lines) == 1 else -1
        assert len(key_lines) == 1
        assert key_length == 64
        assert await _partition_to_regclass(admin, tenant_id) is not None
    finally:
        deprovision = subprocess.run(
            [sys.executable, "-m", "app.cli", "deprovision", "--tenant-id", str(tenant_id)],
            capture_output=True,
            text=True,
            check=False,
        )
    assert deprovision.returncode == 0, deprovision.stderr
    assert await _partition_to_regclass(admin, tenant_id) is None
