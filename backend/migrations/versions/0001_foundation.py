"""Foundation schema: tenancy, audit, documents, chunks, entities, RLS, grants.

Revision ID: 0001_foundation
Revises:
Create Date: 2026-12-15
"""

from __future__ import annotations

from alembic import op

revision = "0001_foundation"
down_revision = None
branch_labels = None
depends_on = None

TENANT_TABLES = (
    "tenants",
    "api_keys",
    "audit_events",
    "documents",
    "document_attempts",
    "document_chunks",
    "chunk_entities",
)

CREATE_TABLES = [
    """
    CREATE TABLE public.tenants (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        name TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE public.api_keys (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id UUID NOT NULL,
        key_hash VARCHAR(64) NOT NULL,
        key_prefix VARCHAR(16) NOT NULL,
        revoked_at TIMESTAMPTZ,
        last_used_at TIMESTAMPTZ,
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT uq_api_keys_key_hash UNIQUE (key_hash),
        CONSTRAINT uq_api_keys_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT fk_api_keys_tenant_id_tenants
            FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE public.audit_events (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id UUID NOT NULL,
        actor_key_id UUID,
        action VARCHAR(128) NOT NULL,
        target_type VARCHAR(64) NOT NULL,
        target_id VARCHAR(128) NOT NULL,
        metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT fk_audit_events_tenant_id_tenants
            FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE RESTRICT,
        CONSTRAINT fk_audit_events_actor_key_id_api_keys
            FOREIGN KEY (tenant_id, actor_key_id)
            REFERENCES public.api_keys(tenant_id, id) ON DELETE RESTRICT
    )
    """,
    """
    CREATE TABLE public.documents (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id UUID NOT NULL,
        document_name VARCHAR(255) NOT NULL,
        content_sha256 VARCHAR(64) NOT NULL,
        status VARCHAR(32) NOT NULL DEFAULT 'pending',
        error TEXT,
        delete_error TEXT,
        -- Intentionally no FK yet: documents <-> document_attempts is circular.
        active_attempt_id UUID,
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT uq_documents_tenant_content_sha256 UNIQUE (tenant_id, content_sha256),
        CONSTRAINT uq_documents_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT ck_documents_status CHECK (
            status IN ('pending', 'processing', 'indexed', 'failed', 'deleting')
        ),
        CONSTRAINT fk_documents_tenant_id_tenants
            FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE public.document_attempts (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id UUID NOT NULL,
        document_id UUID NOT NULL,
        status VARCHAR(32) NOT NULL DEFAULT 'pending',
        error TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT ck_document_attempts_status CHECK (
            status IN ('pending', 'processing', 'failed', 'succeeded')
        ),
        CONSTRAINT fk_document_attempts_tenant_id_tenants
            FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE CASCADE,
        CONSTRAINT fk_document_attempts_document_tenant
            FOREIGN KEY (tenant_id, document_id)
            REFERENCES public.documents(tenant_id, id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE public.document_chunks (
        id UUID NOT NULL DEFAULT gen_random_uuid(),
        tenant_id UUID NOT NULL,
        document_id UUID NOT NULL,
        document_name VARCHAR(255) NOT NULL,
        page_number INTEGER,
        locator JSONB,
        entities JSONB NOT NULL DEFAULT '{}'::jsonb,
        content TEXT NOT NULL,
        embedding_text TEXT NOT NULL,
        embedding vector(384) NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT pk_document_chunks PRIMARY KEY (tenant_id, id),
        CONSTRAINT ck_document_chunks_page_number_positive CHECK (
            page_number IS NULL OR page_number > 0
        ),
        CONSTRAINT fk_document_chunks_tenant_id_tenants
            FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE CASCADE,
        CONSTRAINT fk_document_chunks_document_tenant
            FOREIGN KEY (tenant_id, document_id)
            REFERENCES public.documents(tenant_id, id) ON DELETE CASCADE
    ) PARTITION BY LIST (tenant_id)
    """,
    """
    CREATE TABLE public.chunk_entities (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
        chunk_id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        type VARCHAR(64) NOT NULL,
        raw_text TEXT NOT NULL,
        normalized JSONB,
        start_offset INTEGER NOT NULL,
        end_offset INTEGER NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT ck_chunk_entities_offsets CHECK (
            start_offset >= 0 AND end_offset >= start_offset
        ),
        CONSTRAINT fk_chunk_entities_tenant_id_tenants
            FOREIGN KEY (tenant_id) REFERENCES public.tenants(id) ON DELETE CASCADE,
        CONSTRAINT fk_chunk_entities_chunk FOREIGN KEY (tenant_id, chunk_id)
            REFERENCES public.document_chunks(tenant_id, id) ON DELETE CASCADE
    )
    """,
]

CREATE_INDEXES = [
    "CREATE INDEX idx_api_keys_tenant ON public.api_keys (tenant_id)",
    "CREATE INDEX idx_audit_events_tenant_created ON public.audit_events (tenant_id, created_at)",
    "CREATE INDEX idx_audit_events_actor_key ON public.audit_events (actor_key_id)",
    "CREATE INDEX idx_documents_tenant_status ON public.documents (tenant_id, status)",
    (
        "CREATE INDEX idx_document_attempts_tenant_document "
        "ON public.document_attempts (tenant_id, document_id)"
    ),
    (
        "CREATE INDEX idx_document_chunks_tenant_document "
        "ON public.document_chunks (tenant_id, document_id)"
    ),
    "CREATE INDEX idx_chunk_entities_tenant_type ON public.chunk_entities (tenant_id, type)",
    (
        "CREATE INDEX idx_chunk_entities_normalized_gin "
        "ON public.chunk_entities USING gin (normalized)"
    ),
    # ParadeDB 0.24.1: parent BM25 declaration auto-attaches child BM25 indexes
    # for existing and future LIST partitions. No manual per-child BM25 index.
    (
        "CREATE INDEX idx_document_chunks_bm25 ON public.document_chunks "
        "USING bm25 (id, content) WITH (key_field = 'id')"
    ),
]


def _tenant_policy_sql(table: str, column: str) -> list[str]:
    predicate = f"{column} = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
    return [
        f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY",
        f"CREATE POLICY tenant_isolation ON public.{table} "
        f"USING ({predicate}) WITH CHECK ({predicate})",
    ]


CREATE_AUDIT_TRIGGERS = [
    """
    CREATE FUNCTION public.prevent_audit_events_mutation()
    RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
        RAISE EXCEPTION 'audit_events is append-only' USING ERRCODE = 'insufficient_privilege';
    END;
    $$
    """,
    "REVOKE ALL ON FUNCTION public.prevent_audit_events_mutation() FROM PUBLIC",
    (
        "CREATE TRIGGER trg_audit_events_no_update_delete "
        "BEFORE UPDATE OR DELETE ON public.audit_events "
        "FOR EACH ROW EXECUTE FUNCTION public.prevent_audit_events_mutation()"
    ),
    (
        "CREATE TRIGGER trg_audit_events_no_truncate "
        "BEFORE TRUNCATE ON public.audit_events "
        "FOR EACH STATEMENT EXECUTE FUNCTION public.prevent_audit_events_mutation()"
    ),
]

GRANTS = [
    "REVOKE ALL ON TABLE public.tenants, public.api_keys, public.audit_events, "
    "public.documents, public.document_attempts, public.document_chunks, "
    "public.chunk_entities FROM PUBLIC",
    "GRANT SELECT ON public.tenants TO rag_app",
    "GRANT SELECT ON public.api_keys TO rag_app",
    "GRANT UPDATE (last_used_at) ON public.api_keys TO rag_app",
    "GRANT SELECT, INSERT ON public.audit_events TO rag_app",
    "REVOKE UPDATE, DELETE, TRUNCATE ON public.audit_events FROM rag_app",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON public.documents TO rag_app",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON public.document_attempts TO rag_app",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON public.document_chunks TO rag_app",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON public.chunk_entities TO rag_app",
]


def upgrade() -> None:
    for statement in CREATE_TABLES:
        op.execute(statement)
    for statement in CREATE_INDEXES:
        op.execute(statement)

    for table in TENANT_TABLES:
        column = "id" if table == "tenants" else "tenant_id"
        for statement in _tenant_policy_sql(table, column):
            op.execute(statement)

    # Pre-authentication API-key lookup: the caller has only the computed
    # key_hash in a transaction-local setting; exact hash match only.
    op.execute(
        "CREATE POLICY api_key_auth_lookup ON public.api_keys FOR SELECT "
        "USING (key_hash = NULLIF(current_setting('app.lookup_key_hash', true), ''))"
    )

    for statement in CREATE_AUDIT_TRIGGERS:
        op.execute(statement)
    for statement in GRANTS:
        op.execute(statement)


def downgrade() -> None:
    for statement in [
        "DROP TABLE IF EXISTS public.chunk_entities CASCADE",
        "DROP TABLE IF EXISTS public.document_chunks CASCADE",
        "DROP TABLE IF EXISTS public.document_attempts CASCADE",
        "DROP TABLE IF EXISTS public.documents CASCADE",
        "DROP TABLE IF EXISTS public.audit_events CASCADE",
        "DROP TABLE IF EXISTS public.api_keys CASCADE",
        "DROP TABLE IF EXISTS public.tenants CASCADE",
        "DROP FUNCTION IF EXISTS public.prevent_audit_events_mutation() CASCADE",
    ]:
        op.execute(statement)
