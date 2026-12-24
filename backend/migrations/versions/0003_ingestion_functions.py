"""Narrow SECURITY DEFINER worker tenant-resolution helpers.

Revision ID: 0003_ingestion_functions
Revises: 0002_provisioning_functions
Create Date: 2026-12-24
"""

from __future__ import annotations

from alembic import op

revision = "0003_ingestion_functions"
down_revision = "0002_provisioning_functions"
branch_labels = None
depends_on = None

PREREQS = [
    "GRANT SELECT ON public.documents, public.document_attempts TO rag_provision_owner",
    (
        "CREATE POLICY document_worker_owner_read ON public.documents "
        "FOR SELECT TO rag_provision_owner "
        "USING (current_user = 'rag_provision_owner')"
    ),
    (
        "CREATE POLICY document_attempt_worker_owner_read ON public.document_attempts "
        "FOR SELECT TO rag_provision_owner "
        "USING (current_user = 'rag_provision_owner')"
    ),
]

PROCESSING_FUNCTION = """
CREATE FUNCTION public.resolve_document_tenant_for_processing(
    p_document_id UUID,
    p_attempt_id UUID
)
RETURNS UUID
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
    SELECT d.tenant_id
    FROM public.documents AS d
    INNER JOIN public.document_attempts AS a
      ON a.tenant_id = d.tenant_id
     AND a.document_id = d.id
    WHERE d.id = p_document_id
      AND a.id = p_attempt_id
      AND d.status <> 'deleting'
    LIMIT 1
$$;
"""

PURGE_FUNCTION = """
CREATE FUNCTION public.resolve_document_tenant_for_purge(p_document_id UUID)
RETURNS UUID
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
    SELECT d.tenant_id
    FROM public.documents AS d
    WHERE d.id = p_document_id
      AND d.status = 'deleting'
    LIMIT 1
$$;
"""

SWEEP_FUNCTION = """
CREATE FUNCTION public.list_stale_deleting_documents(
    p_stale_after_seconds INTEGER,
    p_max_rows INTEGER
)
RETURNS SETOF UUID
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF p_stale_after_seconds IS NULL OR p_stale_after_seconds < 0 THEN
        RAISE EXCEPTION 'stale_after_seconds must be non-negative';
    END IF;
    IF p_max_rows IS NULL OR p_max_rows < 1 OR p_max_rows > 1000 THEN
        RAISE EXCEPTION 'max_rows must be between 1 and 1000';
    END IF;

    RETURN QUERY
        SELECT d.id
        FROM public.documents AS d
        WHERE d.status = 'deleting'
          AND d.updated_at <= CURRENT_TIMESTAMP - (p_stale_after_seconds * INTERVAL '1 second')
        ORDER BY d.updated_at ASC, d.id ASC
        LIMIT p_max_rows;
END;
$$;
"""

OWNER_AND_GRANTS = [
    (
        "ALTER FUNCTION public.resolve_document_tenant_for_processing(UUID, UUID) "
        "OWNER TO rag_provision_owner"
    ),
    ("ALTER FUNCTION public.resolve_document_tenant_for_purge(UUID) OWNER TO rag_provision_owner"),
    (
        "ALTER FUNCTION public.list_stale_deleting_documents(INTEGER, INTEGER) "
        "OWNER TO rag_provision_owner"
    ),
    "REVOKE ALL ON FUNCTION public.resolve_document_tenant_for_processing(UUID, UUID) FROM PUBLIC",
    "REVOKE ALL ON FUNCTION public.resolve_document_tenant_for_purge(UUID) FROM PUBLIC",
    "REVOKE ALL ON FUNCTION public.list_stale_deleting_documents(INTEGER, INTEGER) FROM PUBLIC",
    (
        "REVOKE ALL ON FUNCTION public.resolve_document_tenant_for_processing(UUID, UUID) "
        "FROM rag_provisioner, rag_migrator"
    ),
    (
        "REVOKE ALL ON FUNCTION public.resolve_document_tenant_for_purge(UUID) "
        "FROM rag_provisioner, rag_migrator"
    ),
    (
        "REVOKE ALL ON FUNCTION public.list_stale_deleting_documents(INTEGER, INTEGER) "
        "FROM rag_provisioner, rag_migrator"
    ),
    (
        "GRANT EXECUTE ON FUNCTION public.resolve_document_tenant_for_processing(UUID, UUID) "
        "TO rag_app"
    ),
    ("GRANT EXECUTE ON FUNCTION public.resolve_document_tenant_for_purge(UUID) TO rag_app"),
    ("GRANT EXECUTE ON FUNCTION public.list_stale_deleting_documents(INTEGER, INTEGER) TO rag_app"),
]


def upgrade() -> None:
    for statement in PREREQS:
        op.execute(statement)
    op.execute(PROCESSING_FUNCTION)
    op.execute(PURGE_FUNCTION)
    op.execute(SWEEP_FUNCTION)
    for statement in OWNER_AND_GRANTS:
        op.execute(statement)


def downgrade() -> None:
    for statement in [
        "DROP FUNCTION IF EXISTS public.resolve_document_tenant_for_processing(UUID, UUID) CASCADE",
        "DROP FUNCTION IF EXISTS public.resolve_document_tenant_for_purge(UUID) CASCADE",
        "DROP FUNCTION IF EXISTS public.list_stale_deleting_documents(INTEGER, INTEGER) CASCADE",
        "DROP POLICY IF EXISTS document_worker_owner_read ON public.documents",
        "DROP POLICY IF EXISTS document_attempt_worker_owner_read ON public.document_attempts",
        "REVOKE SELECT ON public.documents, public.document_attempts FROM rag_provision_owner",
    ]:
        op.execute(statement)
