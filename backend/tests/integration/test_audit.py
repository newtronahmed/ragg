"""Integration tests for append-only audit, tenant isolation, and mutation denial."""

from __future__ import annotations

import asyncpg
import pytest

from tests.integration.conftest import RoleConnector, TenantFactory


async def test_audit_events_written_and_tenant_isolated(
    connect: RoleConnector, tenant_factory: TenantFactory
) -> None:
    admin = await connect("admin")
    app = await connect("app")
    provisioner = await connect("provisioner")
    tenant_a, _ = await tenant_factory()
    tenant_b, _ = await tenant_factory()

    # Provisioning creates audit events; deprovision adds a revocation event.
    await provisioner.fetchrow("SELECT public.deprovision_tenant($1::uuid)", tenant_b)
    for tenant_id in (tenant_a, tenant_b):
        actions = [
            row["action"]
            for row in await admin.fetch(
                "SELECT action FROM public.audit_events WHERE tenant_id=$1",
                tenant_id,
            )
        ]
        assert "tenant.provisioned" in actions
    deprovisioned_actions = [
        row["action"]
        for row in await admin.fetch(
            "SELECT action FROM public.audit_events WHERE tenant_id=$1", tenant_b
        )
    ]
    assert "tenant.deprovisioned" in deprovisioned_actions

    async with app.transaction():
        await app.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant_a))
        rows = await app.fetch("SELECT tenant_id, target_id FROM public.audit_events")
        assert rows
        assert all(row["tenant_id"] == tenant_a for row in rows)
        assert all(row["target_id"] == str(tenant_a) for row in rows)

    # rag_app has no UPDATE/DELETE/TRUNCATE privilege on audit_events.
    for statement in (
        "UPDATE public.audit_events SET action='tamper' WHERE action='tenant.provisioned'",
        "DELETE FROM public.audit_events WHERE action='tenant.provisioned'",
        "TRUNCATE public.audit_events",
    ):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await app.execute(statement)


async def test_audit_trigger_rejects_mutation_even_for_non_superuser_owner(
    connect: RoleConnector, tenant_factory: TenantFactory
) -> None:
    migrator = await connect("migrator")
    tenant_id, _ = await tenant_factory()

    for statement, with_tenant_arg in (
        ("UPDATE public.audit_events SET action='tamper' WHERE tenant_id=$1", True),
        ("DELETE FROM public.audit_events WHERE tenant_id=$1", True),
        ("TRUNCATE public.audit_events", False),
    ):
        transaction = migrator.transaction()
        await transaction.start()
        try:
            await migrator.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant_id))
            with pytest.raises(asyncpg.PostgresError, match="append-only"):
                if with_tenant_arg:
                    await migrator.execute(statement, tenant_id)
                else:
                    await migrator.execute(statement)
        finally:
            await transaction.rollback()
