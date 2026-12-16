"""Unit tests for invariant checker service with mocked query rows."""

from __future__ import annotations

from typing import Any

import pytest

from app.services.invariants import (
    TENANT_TABLES,
    Violation,
    check_invariants,
    expected_partition_name,
)

TENANT = "11111111-1111-1111-1111-111111111111"


class FakeInvariantConnection:
    def __init__(self, **overrides: Any) -> None:
        self.role_row: dict[str, Any] | None = overrides.get(
            "role_row", {"role_name": "rag_app", "rolsuper": False, "rolbypassrls": False}
        )
        self.rls_rows: list[dict[str, Any]] = overrides.get(
            "rls_rows",
            [
                {
                    "relname": table,
                    "relrowsecurity": True,
                    "relforcerowsecurity": True,
                }
                for table in TENANT_TABLES
            ],
        )
        self.parent_bm25_rows: list[dict[str, Any]] = overrides.get(
            "parent_bm25_rows", [{"indexname": "idx_document_chunks_bm25"}]
        )
        self.tenant_rows: list[dict[str, Any]] = overrides.get(
            "tenant_rows", [{"tenant_id": TENANT}]
        )
        partition = expected_partition_name(TENANT)
        self.partition_rows: list[dict[str, Any]] = overrides.get(
            "partition_rows",
            [
                {
                    "partition_name": partition,
                    "relrowsecurity": True,
                    "relforcerowsecurity": True,
                }
            ],
        )
        self.index_rows: list[dict[str, Any]] = overrides.get(
            "index_rows",
            [
                {
                    "partition_name": partition,
                    "index_name": "dc_hnsw",
                    "indexdef": "CREATE INDEX ... USING hnsw (embedding vector_cosine_ops)",
                },
                {
                    "partition_name": partition,
                    "index_name": "dc_bm25",
                    "indexdef": "CREATE INDEX ... USING bm25 (id, content)",
                },
            ],
        )
        self.fail_query: bool = overrides.get("fail_query", False)

    async def fetchrow(self, query: str, *args: Any) -> Any:
        if self.fail_query:
            raise RuntimeError("database unavailable")
        if "FROM pg_roles" in query:
            return self.role_row
        raise AssertionError(f"unexpected fetchrow: {query}")

    async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
        if self.fail_query:
            raise RuntimeError("database unavailable")
        if "FROM pg_class" in query:
            return self.rls_rows
        if "FROM pg_indexes" in query:
            return self.parent_bm25_rows
        if "list_tenants_for_invariants" in query:
            return self.tenant_rows
        if "JOIN pg_index" in query:
            return self.index_rows
        if "FROM pg_inherits" in query:
            return self.partition_rows
        raise AssertionError(f"unexpected fetch: {query}")


@pytest.mark.asyncio
async def test_healthy_invariants_return_no_violations() -> None:
    violations = await check_invariants(FakeInvariantConnection())  # type: ignore[arg-type]
    assert violations == []


@pytest.mark.asyncio
async def test_superuser_and_bypassrls_violations() -> None:
    conn = FakeInvariantConnection(
        role_row={"role_name": "postgres", "rolsuper": True, "rolbypassrls": True}
    )
    violations = await check_invariants(conn)  # type: ignore[arg-type]
    assert {violation.code for violation in violations} == {"role_superuser", "role_bypassrls"}


@pytest.mark.asyncio
async def test_unreadable_role_and_query_failure_fail_closed() -> None:
    conn = FakeInvariantConnection(role_row=None)
    violations = await check_invariants(conn)  # type: ignore[arg-type]
    assert [violation.code for violation in violations] == ["role_unreadable"]

    failing = FakeInvariantConnection(fail_query=True)
    violations = await check_invariants(failing)  # type: ignore[arg-type]
    assert violations == [
        Violation("invariant_query_failed", "invariant check failed: RuntimeError")
    ]


@pytest.mark.asyncio
async def test_rls_missing_disabled_force_and_parent_bm25_violations() -> None:
    rows = [
        {
            "relname": table,
            "relrowsecurity": table != "documents",
            "relforcerowsecurity": table != "api_keys",
        }
        for table in TENANT_TABLES
        if table != "audit_events"
    ]
    conn = FakeInvariantConnection(rls_rows=rows, parent_bm25_rows=[])
    violations = await check_invariants(conn)  # type: ignore[arg-type]
    codes = {violation.code for violation in violations}
    assert {
        "rls_table_missing",
        "rls_disabled",
        "rls_not_forced",
        "parent_bm25_missing",
    } <= codes


@pytest.mark.asyncio
async def test_partition_missing_hnsw_and_child_rls_violations() -> None:
    partition = expected_partition_name(TENANT)
    rls_off = FakeInvariantConnection(
        partition_rows=[
            {
                "partition_name": partition,
                "relrowsecurity": False,
                "relforcerowsecurity": False,
            }
        ],
        index_rows=[
            {
                "partition_name": partition,
                "index_name": "dc_hnsw",
                "indexdef": "CREATE INDEX ... USING hnsw (embedding vector_cosine_ops)",
            }
        ],
    )
    rls_violations = await check_invariants(rls_off)  # type: ignore[arg-type]
    assert {
        "partition_rls_disabled",
        "partition_rls_not_forced",
        "partition_bm25_missing",
    }.issubset({violation.code for violation in rls_violations})

    bm25_only = FakeInvariantConnection(
        index_rows=[
            {
                "partition_name": partition,
                "index_name": "dc_bm25",
                "indexdef": "CREATE INDEX ... USING bm25 (id, content)",
            }
        ]
    )
    hnsw_violations = await check_invariants(bm25_only)  # type: ignore[arg-type]
    assert {violation.code for violation in hnsw_violations} == {"partition_hnsw_missing"}


@pytest.mark.asyncio
async def test_partition_missing_violation() -> None:
    conn = FakeInvariantConnection(
        tenant_rows=[{"tenant_id": "22222222-2222-2222-2222-222222222222"}],
        partition_rows=[],
    )
    violations = await check_invariants(conn)  # type: ignore[arg-type]
    assert {violation.code for violation in violations} == {"partition_missing"}
