"""Integration tests for role attributes and function/table privilege boundaries."""

from __future__ import annotations

import uuid

import asyncpg
import pytest

from app.services.invariants import check_invariants
from tests.integration.conftest import RoleConnector


async def test_role_attributes_and_function_privileges(connect: RoleConnector) -> None:
    admin = await connect("admin")
    app = await connect("app")

    rows = await admin.fetch(
        "SELECT rolname, rolcanlogin, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole "
        "FROM pg_roles WHERE rolname IN "
        "('rag_app','rag_migrator','rag_provisioner','rag_provision_owner')"
    )
    roles = {row["rolname"]: row for row in rows}
    assert set(roles) == {"rag_app", "rag_migrator", "rag_provisioner", "rag_provision_owner"}
    for name in ("rag_app", "rag_migrator", "rag_provisioner"):
        row = roles[name]
        assert bool(row["rolcanlogin"]) is True
        assert bool(row["rolsuper"]) is False
        assert bool(row["rolbypassrls"]) is False
        assert bool(row["rolcreatedb"]) is False
        assert bool(row["rolcreaterole"]) is False
    owner = roles["rag_provision_owner"]
    assert bool(owner["rolcanlogin"]) is False
    assert bool(owner["rolsuper"]) is False
    assert bool(owner["rolbypassrls"]) is False

    priv = await admin.fetchrow(
        """
        SELECT
          has_function_privilege(
            'rag_provisioner','public.provision_tenant(uuid)','EXECUTE'
          ) AS prov_exec,
          has_function_privilege(
            'rag_provisioner','public.deprovision_tenant(uuid)','EXECUTE'
          ) AS deprov_exec,
          has_function_privilege(
            'rag_provisioner','public.list_tenants_for_invariants()','EXECUTE'
          ) AS list_exec,
          has_function_privilege('rag_app','public.provision_tenant(uuid)','EXECUTE') AS app_prov,
          has_function_privilege(
            'rag_app','public.deprovision_tenant(uuid)','EXECUTE'
          ) AS app_deprov,
          has_function_privilege(
            'rag_app','public.list_tenants_for_invariants()','EXECUTE'
          ) AS app_list
        """
    )
    assert priv["prov_exec"] is True
    assert priv["deprov_exec"] is True
    assert priv["list_exec"] is True
    assert priv["app_prov"] is False
    assert priv["app_deprov"] is False
    assert priv["app_list"] is True

    public_execute = await admin.fetchval(
        """
        SELECT count(*)
        FROM pg_proc p,
             LATERAL aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) acl
        WHERE p.pronamespace = 'public'::regnamespace
          AND p.proname IN ('provision_tenant','deprovision_tenant','list_tenants_for_invariants')
          AND acl.grantee = 0
          AND acl.privilege_type = 'EXECUTE'
        """
    )
    assert public_execute == 0

    for table in ("tenants", "api_keys", "audit_events", "documents", "document_chunks"):
        assert (
            await admin.fetchval(
                "SELECT has_table_privilege('rag_provisioner', $1, 'SELECT')",
                f"public.{table}",
            )
            is False
        )

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await app.fetchrow("SELECT * FROM public.provision_tenant($1::uuid)", uuid.uuid4())
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await app.fetchrow("SELECT public.deprovision_tenant($1::uuid)", uuid.uuid4())

    admin_violations = await check_invariants(admin)
    assert "role_superuser" in {violation.code for violation in admin_violations}
