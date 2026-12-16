"""Integration tests for EXPLAIN partition pruning and BM25 child index use."""

from __future__ import annotations

import uuid

import asyncpg

from tests.integration.conftest import RoleConnector, TenantFactory, partition_name


async def _seed_chunks(admin: asyncpg.Connection, tenant_id: uuid.UUID, content: str) -> uuid.UUID:
    document_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO public.documents (id, tenant_id, document_name, content_sha256) "
        "VALUES ($1, $2, 'explain.pdf', $3)",
        document_id,
        tenant_id,
        f"{tenant_id.hex}"[:64].ljust(64, "0"),
    )
    await admin.execute(
        "INSERT INTO public.document_chunks "
        "(tenant_id, document_id, document_name, page_number, content, embedding_text, embedding) "
        "VALUES ($1, $2, 'explain.pdf', 1, $3, $3, array_fill(0.01::real, ARRAY[384])::vector)",
        tenant_id,
        document_id,
        content,
    )
    return document_id


async def _explain(admin: asyncpg.Connection, query: str) -> str:
    rows = await admin.fetch(f"EXPLAIN (COSTS OFF) {query}")
    return "\n".join(row[0] for row in rows)


async def test_explain_prunes_target_partition_and_uses_bm25_index(
    connect: RoleConnector, tenant_factory: TenantFactory
) -> None:
    admin = await connect("admin")
    tenant_a, _ = await tenant_factory()
    tenant_b, _ = await tenant_factory()
    await _seed_chunks(admin, tenant_a, "tenant a legal contract alpha")
    await _seed_chunks(admin, tenant_b, "tenant b invoice beta")
    partition_a = partition_name(tenant_a)
    partition_b = partition_name(tenant_b)

    vector_plan = await _explain(
        admin,
        "SELECT id FROM public.document_chunks "
        f"WHERE tenant_id = '{tenant_a}'::uuid "
        "ORDER BY embedding <=> array_fill(0.01::real, ARRAY[384])::vector LIMIT 5",
    )
    assert partition_a in vector_plan
    assert partition_b not in vector_plan

    child_bm25_index = await admin.fetchval(
        "SELECT indexname FROM pg_indexes WHERE schemaname='public' AND tablename=$1 "
        "AND indexdef ILIKE '%USING bm25%'",
        partition_a,
    )
    assert child_bm25_index is not None

    for operator, query_text in (
        ("|||", "legal"),
        ("@@@", "legal"),
    ):
        bm25_plan = await _explain(
            admin,
            "SELECT id, pdb.score(id) FROM public.document_chunks "
            f"WHERE tenant_id = '{tenant_a}'::uuid AND content {operator} '{query_text}' "
            "ORDER BY pdb.score(id) DESC LIMIT 5",
        )
        assert partition_a in bm25_plan, bm25_plan
        assert partition_b not in bm25_plan, bm25_plan
        assert "ParadeDB Base Scan" in bm25_plan, bm25_plan
        assert child_bm25_index in bm25_plan or "bm25" in bm25_plan.lower(), bm25_plan

    matched = await admin.fetch(
        "SELECT content FROM public.document_chunks "
        f"WHERE tenant_id = '{tenant_a}'::uuid AND content ||| 'legal'"
    )
    assert [row["content"] for row in matched] == ["tenant a legal contract alpha"]

    app = await connect("app")
    async with app.transaction():
        await app.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant_a))
        app_vector_plan = await _explain(
            app,
            "SELECT id FROM public.document_chunks "
            f"WHERE tenant_id = '{tenant_a}'::uuid "
            "ORDER BY embedding <=> array_fill(0.01::real, ARRAY[384])::vector LIMIT 5",
        )
        assert partition_a in app_vector_plan
        assert partition_b not in app_vector_plan
        app_bm25_plan = await _explain(
            app,
            "SELECT id, pdb.score(id) FROM public.document_chunks "
            f"WHERE tenant_id = '{tenant_a}'::uuid AND content ||| 'legal' "
            "ORDER BY pdb.score(id) DESC LIMIT 5",
        )
        assert partition_a in app_bm25_plan
        assert partition_b not in app_bm25_plan
        assert "ParadeDB Base Scan" in app_bm25_plan
        assert child_bm25_index in app_bm25_plan or "bm25" in app_bm25_plan.lower()
