"""Integration tests for narrow worker tenant-resolution helpers (migration 0003)."""

from __future__ import annotations

import uuid

import asyncpg
import pytest

from tests.integration.conftest import RoleConnector, TenantFactory

FUNCTION_SIGNATURES = {
    "resolve_document_tenant_for_processing": (
        "resolve_document_tenant_for_processing(uuid,uuid) -> uuid"
    ),
    "resolve_document_tenant_for_purge": "resolve_document_tenant_for_purge(uuid) -> uuid",
    "list_stale_deleting_documents": (
        "list_stale_deleting_documents(integer,integer) -> setof uuid"
    ),
}


async def _seed_document(
    admin: asyncpg.Connection,
    tenant_id: uuid.UUID,
    *,
    status: str = "pending",
    age_seconds: int = 0,
    document_id: uuid.UUID | None = None,
) -> uuid.UUID:
    doc_id = document_id or uuid.uuid4()
    sha = (uuid.uuid4().hex + uuid.uuid4().hex)[:64]
    await admin.execute(
        """
        INSERT INTO public.documents
            (id, tenant_id, document_name, content_sha256, status, updated_at)
        VALUES ($1, $2, 'worker-test.pdf', $3, $4,
                CURRENT_TIMESTAMP - ($5::int * INTERVAL '1 second'))
        """,
        doc_id,
        tenant_id,
        sha,
        status,
        age_seconds,
    )
    return doc_id


async def _seed_attempt(
    admin: asyncpg.Connection,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    *,
    status: str = "pending",
) -> uuid.UUID:
    attempt_id = uuid.uuid4()
    await admin.execute(
        """
        INSERT INTO public.document_attempts (id, tenant_id, document_id, status)
        VALUES ($1, $2, $3, $4)
        """,
        attempt_id,
        tenant_id,
        document_id,
        status,
    )
    return attempt_id


async def _cleanup_documents(admin: asyncpg.Connection, document_ids: list[uuid.UUID]) -> None:
    if document_ids:
        await admin.execute(
            "DELETE FROM public.documents WHERE id = ANY($1::uuid[])",
            document_ids,
        )


async def test_worker_helpers_metadata_ownership_grants_and_owner_policies(
    connect: RoleConnector,
) -> None:
    admin = await connect("admin")
    provisioner = await connect("provisioner")

    functions = await admin.fetch(
        """
        SELECT p.proname,
               pg_get_function_identity_arguments(p.oid) AS args,
               pg_get_function_result(p.oid) AS result,
               p.prosecdef,
               p.provolatile::text AS provolatile,
               p.proconfig,
               p.proretset,
               r.rolname AS owner
        FROM pg_proc p
        JOIN pg_roles r ON r.oid = p.proowner
        WHERE p.pronamespace = 'public'::regnamespace
          AND p.proname = ANY($1::text[])
        ORDER BY p.proname
        """,
        list(FUNCTION_SIGNATURES),
    )
    assert len(functions) == 3
    by_name = {row["proname"]: row for row in functions}
    for name, signature in FUNCTION_SIGNATURES.items():
        row = by_name[name]
        assert row["owner"] == "rag_provision_owner"
        assert row["prosecdef"] is True
        assert row["provolatile"] == "s"
        assert row["proconfig"] is not None
        search_path_setting = next(
            (item for item in row["proconfig"] if item.startswith("search_path=")),
            "",
        )
        assert search_path_setting.replace(" ", "") == "search_path=pg_catalog,public"
        expected_result = signature.split(" -> ")[1]
        assert row["result"].lower() == expected_result
        assert row["proretset"] is expected_result.startswith("setof ")

    # Effective execute privileges: app can execute; provisioner cannot.
    privilege_rows = await admin.fetchrow(
        """
        SELECT
          has_function_privilege(
            'rag_app', 'public.resolve_document_tenant_for_processing(uuid, uuid)', 'EXECUTE'
          ) AS app_process,
          has_function_privilege(
            'rag_app', 'public.resolve_document_tenant_for_purge(uuid)', 'EXECUTE'
          ) AS app_purge,
          has_function_privilege(
            'rag_app', 'public.list_stale_deleting_documents(integer, integer)', 'EXECUTE'
          ) AS app_sweep,
          has_function_privilege(
            'rag_provisioner',
            'public.resolve_document_tenant_for_processing(uuid, uuid)', 'EXECUTE'
          ) AS prov_process,
          has_function_privilege(
            'rag_provisioner', 'public.resolve_document_tenant_for_purge(uuid)', 'EXECUTE'
          ) AS prov_purge,
          has_function_privilege(
            'rag_provisioner',
            'public.list_stale_deleting_documents(integer, integer)', 'EXECUTE'
          ) AS prov_sweep
        """
    )
    assert privilege_rows["app_process"] is True
    assert privilege_rows["app_purge"] is True
    assert privilege_rows["app_sweep"] is True
    assert privilege_rows["prov_process"] is False
    assert privilege_rows["prov_purge"] is False
    assert privilege_rows["prov_sweep"] is False

    acl_grantees = await admin.fetch(
        """
        SELECT DISTINCT r.rolname
        FROM pg_proc p
        JOIN LATERAL aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) acl
          ON TRUE
        JOIN pg_roles r ON r.oid = acl.grantee
        WHERE p.pronamespace = 'public'::regnamespace
          AND p.proname = ANY($1::text[])
          AND acl.privilege_type = 'EXECUTE'
          AND acl.grantee <> p.proowner
        """,
        list(FUNCTION_SIGNATURES),
    )
    assert {row["rolname"] for row in acl_grantees} == {"rag_app"}

    public_execute = await admin.fetchval(
        """
        SELECT count(*)
        FROM pg_proc p
        JOIN LATERAL aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) acl
          ON TRUE
        WHERE p.pronamespace = 'public'::regnamespace
          AND p.proname = ANY($1::text[])
          AND acl.grantee = 0
          AND acl.privilege_type = 'EXECUTE'
        """,
        list(FUNCTION_SIGNATURES),
    )
    assert public_execute == 0

    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await provisioner.fetchval(
            "SELECT public.resolve_document_tenant_for_processing($1::uuid, $2::uuid)",
            uuid.uuid4(),
            uuid.uuid4(),
        )
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await provisioner.fetchval(
            "SELECT public.resolve_document_tenant_for_purge($1::uuid)", uuid.uuid4()
        )
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await provisioner.fetch("SELECT * FROM public.list_stale_deleting_documents(0, 1)")

    owner_privs = await admin.fetchrow(
        """
        SELECT
          has_table_privilege('rag_provision_owner', 'public.documents', 'SELECT') AS d_sel,
          has_table_privilege('rag_provision_owner', 'public.documents', 'INSERT') AS d_ins,
          has_table_privilege('rag_provision_owner', 'public.documents', 'UPDATE') AS d_upd,
          has_table_privilege('rag_provision_owner', 'public.documents', 'DELETE') AS d_del,
          has_table_privilege('rag_provision_owner', 'public.document_attempts', 'SELECT')
            AS a_sel,
          has_table_privilege('rag_provision_owner', 'public.document_attempts', 'INSERT')
            AS a_ins,
          has_table_privilege('rag_provision_owner', 'public.document_attempts', 'UPDATE')
            AS a_upd,
          has_table_privilege('rag_provision_owner', 'public.document_attempts', 'DELETE')
            AS a_del
        """
    )
    assert owner_privs["d_sel"] is True
    assert owner_privs["a_sel"] is True
    for column in ("d_ins", "d_upd", "d_del", "a_ins", "a_upd", "a_del"):
        assert owner_privs[column] is False

    policies = await admin.fetch(
        """
        SELECT tablename, policyname, cmd, qual, permissive, roles
        FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename IN ('documents', 'document_attempts')
          AND (policyname LIKE 'document%worker%' OR qual LIKE '%rag_provision_owner%')
        ORDER BY tablename, policyname
        """
    )
    policy_by_name = {row["policyname"]: row for row in policies}
    assert set(policy_by_name) == {
        "document_worker_owner_read",
        "document_attempt_worker_owner_read",
    }
    for row in policies:
        assert row["cmd"] == "SELECT"
        assert row["permissive"] == "PERMISSIVE"
        roles_value = row["roles"]
        if isinstance(roles_value, str):
            assert roles_value.strip("{}") == "rag_provision_owner"
        else:
            assert list(roles_value) == ["rag_provision_owner"]
        assert "rag_provision_owner" in (row["qual"] or "")
    assert policy_by_name["document_worker_owner_read"]["tablename"] == "documents"
    assert policy_by_name["document_attempt_worker_owner_read"]["tablename"] == "document_attempts"

    non_select_owner_policies = await admin.fetchval(
        """
        SELECT count(*)
        FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename IN ('documents', 'document_attempts')
          AND qual LIKE '%rag_provision_owner%'
          AND cmd <> 'SELECT'
        """
    )
    assert non_select_owner_policies == 0

    owner_role = await admin.fetchrow(
        "SELECT rolcanlogin, rolsuper, rolbypassrls FROM pg_roles "
        "WHERE rolname = 'rag_provision_owner'"
    )
    assert owner_role["rolcanlogin"] is False
    assert owner_role["rolsuper"] is False
    assert owner_role["rolbypassrls"] is False


async def test_processing_and_purge_helpers_tenant_resolution_and_rls(
    connect: RoleConnector,
    tenant_factory: TenantFactory,
) -> None:
    admin = await connect("admin")
    app = await connect("app")
    tenant_a, _ = await tenant_factory()
    tenant_b, _ = await tenant_factory()
    created_documents: list[uuid.UUID] = []
    try:
        doc_a_pending = await _seed_document(admin, tenant_a, status="pending")
        att_a_pending = await _seed_attempt(admin, tenant_a, doc_a_pending)
        doc_a_indexed = await _seed_document(admin, tenant_a, status="indexed")
        att_a_indexed = await _seed_attempt(admin, tenant_a, doc_a_indexed, status="succeeded")
        doc_a_deleting = await _seed_document(admin, tenant_a, status="deleting", age_seconds=30)
        att_a_deleting = await _seed_attempt(admin, tenant_a, doc_a_deleting)
        doc_b_pending = await _seed_document(admin, tenant_b, status="pending")
        att_b_pending = await _seed_attempt(admin, tenant_b, doc_b_pending)
        doc_b_deleting = await _seed_document(admin, tenant_b, status="deleting", age_seconds=30)
        att_b_deleting = await _seed_attempt(admin, tenant_b, doc_b_deleting)
        created_documents.extend(
            [
                doc_a_pending,
                doc_a_indexed,
                doc_a_deleting,
                doc_b_pending,
                doc_b_deleting,
            ]
        )

        # Owner policies must not grant rag_app cross-tenant direct reads.
        async with app.transaction():
            assert await app.fetchval("SELECT count(*) FROM public.documents") == 0
            assert await app.fetchval("SELECT count(*) FROM public.document_attempts") == 0
        async with app.transaction():
            await app.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant_a))
            visible_docs = {row["id"] for row in await app.fetch("SELECT id FROM public.documents")}
            assert visible_docs == {doc_a_pending, doc_a_indexed, doc_a_deleting}
            assert doc_b_pending not in visible_docs
            visible_attempts = {
                row["document_id"]
                for row in await app.fetch("SELECT document_id FROM public.document_attempts")
            }
            assert visible_attempts == {doc_a_pending, doc_a_indexed, doc_a_deleting}
            assert doc_b_pending not in visible_attempts
            assert doc_b_deleting not in visible_attempts
        async with app.transaction():
            await app.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant_b))
            visible_docs = {row["id"] for row in await app.fetch("SELECT id FROM public.documents")}
            assert visible_docs == {doc_b_pending, doc_b_deleting}

        # Valid processing resolutions return only the tenant UUID.
        resolved = await app.fetchval(
            "SELECT public.resolve_document_tenant_for_processing($1::uuid, $2::uuid)",
            doc_a_pending,
            att_a_pending,
        )
        assert resolved == tenant_a
        resolved = await app.fetchval(
            "SELECT public.resolve_document_tenant_for_processing($1::uuid, $2::uuid)",
            doc_a_indexed,
            att_a_indexed,
        )
        assert resolved == tenant_a
        resolved = await app.fetchval(
            "SELECT public.resolve_document_tenant_for_processing($1::uuid, $2::uuid)",
            doc_b_pending,
            att_b_pending,
        )
        assert resolved == tenant_b

        # Invalid/mismatched/deleting/missing cases return NULL.
        invalid_cases = [
            (doc_a_pending, att_b_pending),  # attempt belongs to another document
            (doc_a_pending, uuid.uuid4()),  # unknown attempt
            (uuid.uuid4(), att_a_pending),  # unknown document
            (doc_a_deleting, att_a_deleting),  # deleting document refused
            (doc_b_deleting, att_b_deleting),  # deleting document refused
            (doc_a_pending, None),
            (None, att_a_pending),
            (None, None),
        ]
        for doc_id, attempt_id in invalid_cases:
            result = await app.fetchval(
                "SELECT public.resolve_document_tenant_for_processing($1::uuid, $2::uuid)",
                doc_id,
                attempt_id,
            )
            assert result is None

        # Purge resolution only returns tenant for existing deleting documents.
        for doc_id, expected in (
            (doc_a_deleting, tenant_a),
            (doc_b_deleting, tenant_b),
        ):
            result = await app.fetchval(
                "SELECT public.resolve_document_tenant_for_purge($1::uuid)", doc_id
            )
            assert result == expected
        for doc_id in (
            doc_a_pending,
            doc_a_indexed,
            doc_b_pending,
            uuid.uuid4(),
            None,
        ):
            result = await app.fetchval(
                "SELECT public.resolve_document_tenant_for_purge($1::uuid)", doc_id
            )
            assert result is None

        # Helper result values are UUIDs, never tenant ids/content columns.
        row = await app.fetchrow(
            "SELECT public.resolve_document_tenant_for_processing($1::uuid, $2::uuid) AS resolved",
            doc_a_pending,
            att_a_pending,
        )
        assert isinstance(row["resolved"], uuid.UUID)
        assert list(row.keys()) == ["resolved"]
    finally:
        await _cleanup_documents(admin, created_documents)


async def test_stale_deleting_sweeper_ordering_bounds_and_failures(
    connect: RoleConnector,
    tenant_factory: TenantFactory,
) -> None:
    admin = await connect("admin")
    app = await connect("app")
    tenant_a, _ = await tenant_factory()
    tenant_b, _ = await tenant_factory()
    created_documents: list[uuid.UUID] = []
    try:
        oldest_a = await _seed_document(admin, tenant_a, status="deleting", age_seconds=1000)
        middle_b = await _seed_document(admin, tenant_b, status="deleting", age_seconds=800)
        newer_a = await _seed_document(admin, tenant_a, status="deleting", age_seconds=500)
        fresh_a = await _seed_document(admin, tenant_a, status="deleting", age_seconds=10)
        old_pending = await _seed_document(admin, tenant_a, status="pending", age_seconds=2000)
        old_indexed = await _seed_document(admin, tenant_a, status="indexed", age_seconds=2000)
        created_documents.extend([oldest_a, middle_b, newer_a, fresh_a, old_pending, old_indexed])

        rows = await app.fetch(
            "SELECT public.list_stale_deleting_documents($1::int, $2::int) AS id",
            300,
            10,
        )
        ids = [row["id"] for row in rows]
        assert ids == [oldest_a, middle_b, newer_a]
        assert fresh_a not in ids
        assert old_pending not in ids
        assert old_indexed not in ids
        assert all(isinstance(item, uuid.UUID) for item in ids)
        assert all(list(row.keys()) == ["id"] for row in rows)

        limited = await app.fetch(
            "SELECT public.list_stale_deleting_documents($1::int, $2::int) AS id",
            300,
            2,
        )
        assert [row["id"] for row in limited] == [oldest_a, middle_b]

        single = await app.fetch(
            "SELECT public.list_stale_deleting_documents($1::int, $2::int) AS id",
            300,
            1,
        )
        assert [row["id"] for row in single] == [oldest_a]

        # Threshold 0 includes fresh deleting rows (still excludes non-deleting).
        all_deleting = await app.fetch(
            "SELECT public.list_stale_deleting_documents($1::int, $2::int) AS id",
            0,
            10,
        )
        all_ids = [row["id"] for row in all_deleting]
        assert set(all_ids) == {oldest_a, middle_b, newer_a, fresh_a}
        assert all_ids[:3] == [oldest_a, middle_b, newer_a]

        for stale_after, max_rows, pattern in (
            (300, 0, "max_rows"),
            (300, -1, "max_rows"),
            (300, 1001, "max_rows"),
            (-1, 1, "stale_after_seconds"),
            (None, 1, "stale_after_seconds"),
            (300, None, "max_rows"),
        ):
            with pytest.raises(asyncpg.RaiseError, match=pattern):
                await app.fetch(
                    "SELECT * FROM public.list_stale_deleting_documents($1::int, $2::int)",
                    stale_after,
                    max_rows,
                )
    finally:
        await _cleanup_documents(admin, created_documents)
