"""Database invariant checks shared by health endpoints and the admin CLI."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

TENANT_TABLES = (
    "tenants",
    "api_keys",
    "audit_events",
    "documents",
    "document_attempts",
    "document_chunks",
    "chunk_entities",
)

ROLE_QUERY = (
    "SELECT current_user AS role_name, r.rolsuper, r.rolbypassrls "
    "FROM pg_roles r WHERE r.rolname = current_user"
)
_TABLE_LIST = ",".join(f"'{table}'" for table in TENANT_TABLES)
RLS_QUERY = (
    "SELECT relname, relrowsecurity, relforcerowsecurity "
    "FROM pg_class WHERE relnamespace = 'public'::regnamespace "
    f"AND relname IN ({_TABLE_LIST})"
)
PARENT_BM25_QUERY = (
    "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' "
    "AND tablename = 'document_chunks' AND indexdef ILIKE '%USING bm25%'"
)
TENANTS_QUERY = "SELECT tenant_id FROM public.list_tenants_for_invariants()"
PARTITIONS_QUERY = (
    "SELECT c.relname AS partition_name, c.relrowsecurity, c.relforcerowsecurity "
    "FROM pg_inherits inh JOIN pg_class c ON c.oid = inh.inhrelid "
    "WHERE inh.inhparent = 'public.document_chunks'::regclass"
)
PARTITION_INDEXES_QUERY = (
    "SELECT c.relname AS partition_name, i.relname AS index_name, "
    "pg_get_indexdef(ix.indexrelid) AS indexdef "
    "FROM pg_inherits inh "
    "JOIN pg_class c ON c.oid = inh.inhrelid "
    "JOIN pg_index ix ON ix.indrelid = c.oid "
    "JOIN pg_class i ON i.oid = ix.indexrelid "
    "WHERE inh.inhparent = 'public.document_chunks'::regclass"
)


class InvariantConnection(Protocol):
    async def fetchrow(self, query: str, *args: Any) -> Any: ...

    async def fetch(self, query: str, *args: Any) -> Sequence[Any]: ...


@dataclass(frozen=True)
class Violation:
    code: str
    message: str


def expected_partition_name(tenant_id: Any) -> str:
    return f"document_chunks_tenant_{str(tenant_id).replace('-', '')}"


def _method_present(indexdef: str, method: str) -> bool:
    return f"using {method.lower()}" in indexdef.lower()


async def check_invariants(connection: InvariantConnection) -> list[Violation]:
    """Return violations; any query failure fails closed as a violation."""
    try:
        violations: list[Violation] = []

        role_row = await connection.fetchrow(ROLE_QUERY)
        if role_row is None:
            violations.append(
                Violation("role_unreadable", "current database role could not be inspected")
            )
        else:
            role_name = role_row["role_name"]
            if bool(role_row["rolsuper"]):
                violations.append(
                    Violation(
                        "role_superuser",
                        f"connected role {role_name!r} is a superuser; "
                        "application traffic must not use it",
                    )
                )
            if bool(role_row["rolbypassrls"]):
                violations.append(
                    Violation(
                        "role_bypassrls",
                        f"connected role {role_name!r} has BYPASSRLS; "
                        "application traffic must not use it",
                    )
                )

        rls_rows = {row["relname"]: row for row in await connection.fetch(RLS_QUERY)}
        for table in TENANT_TABLES:
            row = rls_rows.get(table)
            if row is None:
                violations.append(
                    Violation("rls_table_missing", f"tenant table {table!r} was not found")
                )
                continue
            if not bool(row["relrowsecurity"]):
                violations.append(
                    Violation("rls_disabled", f"row level security is disabled on {table!r}")
                )
            if not bool(row["relforcerowsecurity"]):
                violations.append(
                    Violation(
                        "rls_not_forced",
                        f"row level security is not forced on {table!r}",
                    )
                )

        parent_bm25 = await connection.fetch(PARENT_BM25_QUERY)
        if not parent_bm25:
            violations.append(
                Violation(
                    "parent_bm25_missing",
                    "document_chunks has no parent USING bm25 index declaration",
                )
            )

        tenant_rows = await connection.fetch(TENANTS_QUERY)
        partition_rows = {
            row["partition_name"]: row for row in await connection.fetch(PARTITIONS_QUERY)
        }
        indexes_by_partition: dict[str, set[str]] = {}
        for row in await connection.fetch(PARTITION_INDEXES_QUERY):
            indexdef = row["indexdef"]
            methods = indexes_by_partition.setdefault(row["partition_name"], set())
            for method in ("hnsw", "bm25"):
                if _method_present(indexdef, method):
                    methods.add(method)

        for tenant_row in tenant_rows:
            tenant_id = tenant_row["tenant_id"]
            partition_name = expected_partition_name(tenant_id)
            partition = partition_rows.get(partition_name)
            if partition is None:
                violations.append(
                    Violation(
                        "partition_missing",
                        f"tenant {tenant_id} has no partition {partition_name!r}",
                    )
                )
                continue
            if not bool(partition["relrowsecurity"]):
                violations.append(
                    Violation(
                        "partition_rls_disabled",
                        f"partition {partition_name!r} has RLS disabled",
                    )
                )
            if not bool(partition["relforcerowsecurity"]):
                violations.append(
                    Violation(
                        "partition_rls_not_forced",
                        f"partition {partition_name!r} does not force RLS",
                    )
                )
            methods = indexes_by_partition.get(partition_name, set())
            if "hnsw" not in methods:
                violations.append(
                    Violation(
                        "partition_hnsw_missing",
                        f"partition {partition_name!r} has no HNSW index",
                    )
                )
            if "bm25" not in methods:
                violations.append(
                    Violation(
                        "partition_bm25_missing",
                        f"partition {partition_name!r} has no BM25 index",
                    )
                )
        return violations
    except Exception as exc:  # fail closed: query errors are violations, never healthy
        return [
            Violation(
                "invariant_query_failed",
                f"invariant check failed: {type(exc).__name__}",
            )
        ]
