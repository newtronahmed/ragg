"""Provisioning functions: tenant partition lifecycle and invariant helper.

Revision ID: 0002_provisioning_functions
Revises: 0001_foundation
Create Date: 2026-12-16
"""

from __future__ import annotations

from alembic import op

revision = "0002_provisioning_functions"
down_revision = "0001_foundation"
branch_labels = None
depends_on = None

PREREQS = [
    "ALTER TABLE public.tenants ADD COLUMN IF NOT EXISTS deprovisioned_at TIMESTAMPTZ",
    "GRANT USAGE, CREATE ON SCHEMA public TO rag_provision_owner",
    (
        "GRANT SELECT, INSERT, UPDATE, DELETE ON public.tenants, public.api_keys, "
        "public.audit_events TO rag_provision_owner"
    ),
    "ALTER TABLE public.document_chunks OWNER TO rag_provision_owner",
    "ALTER TABLE public.chunk_entities OWNER TO rag_provision_owner",
    (
        "CREATE POLICY tenant_invariant_admin_read ON public.tenants FOR SELECT "
        "USING (current_user = 'rag_provision_owner')"
    ),
]

PROVISION_FUNCTION = """
CREATE FUNCTION public.provision_tenant(p_tenant_id UUID)
RETURNS TABLE (
    tenant_id UUID,
    key_id UUID,
    key_prefix TEXT,
    plaintext_key TEXT,
    created BOOLEAN
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_hex TEXT := replace(p_tenant_id::text, '-', '');
    v_partition TEXT := format('document_chunks_tenant_%s', v_hex);
    v_hnsw_index TEXT := format('dc_%s_embedding_hnsw', v_hex);
    v_existing_tenant UUID;
    v_deprovisioned_at TIMESTAMPTZ;
    v_existing_key_id UUID;
    v_existing_prefix TEXT;
    v_plain_key TEXT;
    v_key_hash TEXT;
    v_key_prefix TEXT;
    v_key_id UUID;
BEGIN
    IF p_tenant_id IS NULL THEN
        RAISE EXCEPTION 'tenant_id is required';
    END IF;

    -- Serialize concurrent provisioning calls for the same tenant; loser then
    -- observes the winner's committed state and returns the no-op result.
    PERFORM pg_advisory_xact_lock(hashtextextended(p_tenant_id::text, 0));
    PERFORM set_config('app.tenant_id', p_tenant_id::text, true);

    SELECT t.id, t.deprovisioned_at INTO v_existing_tenant, v_deprovisioned_at
    FROM public.tenants t
    WHERE t.id = p_tenant_id;

    IF v_existing_tenant IS NOT NULL THEN
        IF v_deprovisioned_at IS NOT NULL THEN
            RAISE EXCEPTION 'tenant % is deprovisioned; re-provisioning is not supported',
                p_tenant_id;
        END IF;
        IF to_regclass(format('public.%I', v_partition)) IS NULL THEN
            RAISE EXCEPTION 'partial provisioning state: tenant % has no partition %',
                p_tenant_id, v_partition;
        END IF;
        IF to_regclass(format('public.%I', v_hnsw_index)) IS NULL THEN
            RAISE EXCEPTION 'partial provisioning state: tenant % partition lacks HNSW index %',
                p_tenant_id, v_hnsw_index;
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM pg_indexes
            WHERE schemaname = 'public'
              AND tablename = v_partition
              AND indexdef ILIKE '%USING bm25%'
        ) THEN
            RAISE EXCEPTION 'partial provisioning state: tenant % partition lacks BM25 index',
                p_tenant_id;
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM pg_class c
            WHERE c.relnamespace = 'public'::regnamespace
              AND c.relname = v_partition
              AND c.relrowsecurity AND c.relforcerowsecurity
        ) OR NOT EXISTS (
            SELECT 1 FROM pg_policies
            WHERE schemaname = 'public'
              AND tablename = v_partition
              AND policyname = 'tenant_isolation'
        ) THEN
            RAISE EXCEPTION 'partial provisioning state: tenant % partition lacks forced RLS',
                p_tenant_id;
        END IF;
        SELECT ak.id, ak.key_prefix
        INTO v_existing_key_id, v_existing_prefix
        FROM public.api_keys ak
        WHERE ak.tenant_id = p_tenant_id AND ak.revoked_at IS NULL
        ORDER BY ak.created_at
        LIMIT 1;
        IF v_existing_key_id IS NULL THEN
            RAISE EXCEPTION 'partial provisioning state: tenant % has no active api key',
                p_tenant_id;
        END IF;
        RETURN QUERY
            SELECT p_tenant_id, v_existing_key_id, v_existing_prefix, NULL::text, FALSE;
        RETURN;
    END IF;

    EXECUTE format(
        'CREATE TABLE public.%I PARTITION OF public.document_chunks FOR VALUES IN (%L)',
        v_partition, p_tenant_id
    );
    EXECUTE format(
        'CREATE INDEX %I ON public.%I USING hnsw (embedding vector_cosine_ops) '
        'WITH (m = 16, ef_construction = 64)',
        v_hnsw_index, v_partition
    );
    EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', v_partition);
    EXECUTE format('ALTER TABLE public.%I FORCE ROW LEVEL SECURITY', v_partition);
    EXECUTE format(
        'CREATE POLICY tenant_isolation ON public.%I '
        'USING (tenant_id = NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid) '
        'WITH CHECK (tenant_id = NULLIF(current_setting(''app.tenant_id'', true), '''')::uuid)',
        v_partition
    );

    INSERT INTO public.tenants (id, name)
    VALUES (p_tenant_id, 'tenant ' || left(p_tenant_id::text, 8));

    v_plain_key := replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', '');
    v_key_prefix := left(v_plain_key, 8);
    v_key_hash := encode(sha256(convert_to(v_plain_key, 'UTF8')), 'hex');

    INSERT INTO public.api_keys (tenant_id, key_hash, key_prefix)
    VALUES (p_tenant_id, v_key_hash, v_key_prefix)
    RETURNING id INTO v_key_id;

    INSERT INTO public.audit_events (
        tenant_id, actor_key_id, action, target_type, target_id, metadata
    )
    VALUES (
        p_tenant_id, v_key_id, 'tenant.provisioned', 'tenant', p_tenant_id::text,
        jsonb_build_object('key_id', v_key_id, 'key_prefix', v_key_prefix)
    );

    RETURN QUERY
        SELECT p_tenant_id, v_key_id, v_key_prefix, v_plain_key, TRUE;
END;
$$;
"""

DEPROVISION_FUNCTION = """
CREATE FUNCTION public.deprovision_tenant(p_tenant_id UUID)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    v_hex TEXT := replace(p_tenant_id::text, '-', '');
    v_partition TEXT := format('document_chunks_tenant_%s', v_hex);
    v_existing_tenant UUID;
    v_deprovisioned_at TIMESTAMPTZ;
    v_revoked INTEGER := 0;
BEGIN
    IF p_tenant_id IS NULL THEN
        RAISE EXCEPTION 'tenant_id is required';
    END IF;

    PERFORM pg_advisory_xact_lock(hashtextextended(p_tenant_id::text, 0));
    PERFORM set_config('app.tenant_id', p_tenant_id::text, true);

    SELECT t.id, t.deprovisioned_at INTO v_existing_tenant, v_deprovisioned_at
    FROM public.tenants t
    WHERE t.id = p_tenant_id;
    IF v_existing_tenant IS NULL THEN
        RAISE EXCEPTION 'tenant not found: %', p_tenant_id;
    END IF;
    IF v_deprovisioned_at IS NOT NULL THEN
        IF to_regclass(format('public.%I', v_partition)) IS NOT NULL THEN
            RAISE EXCEPTION 'partial deprovisioned state: tenant % still has partition %',
                p_tenant_id, v_partition;
        END IF;
        RETURN;
    END IF;

    IF to_regclass(format('public.%I', v_partition)) IS NOT NULL THEN
        DELETE FROM public.chunk_entities ce
        USING public.document_chunks dc
        WHERE ce.tenant_id = p_tenant_id
          AND dc.tenant_id = p_tenant_id
          AND ce.chunk_id = dc.id;
        EXECUTE format(
            'ALTER TABLE public.document_chunks DETACH PARTITION public.%I',
            v_partition
        );
        EXECUTE format('DROP TABLE public.%I', v_partition);
    END IF;

    UPDATE public.tenants
    SET deprovisioned_at = COALESCE(deprovisioned_at, CURRENT_TIMESTAMP)
    WHERE id = p_tenant_id;

    UPDATE public.api_keys
    SET revoked_at = COALESCE(revoked_at, CURRENT_TIMESTAMP)
    WHERE tenant_id = p_tenant_id AND revoked_at IS NULL;
    GET DIAGNOSTICS v_revoked = ROW_COUNT;

    INSERT INTO public.audit_events (
        tenant_id, actor_key_id, action, target_type, target_id, metadata
    )
    VALUES (
        p_tenant_id, NULL, 'tenant.deprovisioned', 'tenant', p_tenant_id::text,
        jsonb_build_object('revoked_keys', v_revoked)
    );
END;
$$;
"""

INVARIANT_HELPER_FUNCTION = """
CREATE FUNCTION public.list_tenants_for_invariants()
RETURNS TABLE (tenant_id UUID)
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
    SELECT t.id FROM public.tenants t
    WHERE t.deprovisioned_at IS NULL
    ORDER BY t.id
$$;
"""

OWNER_AND_GRANTS = [
    "ALTER FUNCTION public.provision_tenant(UUID) OWNER TO rag_provision_owner",
    "ALTER FUNCTION public.deprovision_tenant(UUID) OWNER TO rag_provision_owner",
    "ALTER FUNCTION public.list_tenants_for_invariants() OWNER TO rag_provision_owner",
    "REVOKE ALL ON FUNCTION public.provision_tenant(UUID) FROM PUBLIC",
    "REVOKE ALL ON FUNCTION public.deprovision_tenant(UUID) FROM PUBLIC",
    "REVOKE ALL ON FUNCTION public.list_tenants_for_invariants() FROM PUBLIC",
    "REVOKE ALL ON FUNCTION public.provision_tenant(UUID) FROM rag_app",
    "REVOKE ALL ON FUNCTION public.deprovision_tenant(UUID) FROM rag_app",
    "GRANT EXECUTE ON FUNCTION public.provision_tenant(UUID) TO rag_provisioner",
    "GRANT EXECUTE ON FUNCTION public.deprovision_tenant(UUID) TO rag_provisioner",
    ("GRANT EXECUTE ON FUNCTION public.list_tenants_for_invariants() TO rag_provisioner, rag_app"),
]


def upgrade() -> None:
    for statement in PREREQS:
        op.execute(statement)
    op.execute(PROVISION_FUNCTION)
    op.execute(DEPROVISION_FUNCTION)
    op.execute(INVARIANT_HELPER_FUNCTION)
    for statement in OWNER_AND_GRANTS:
        op.execute(statement)


def downgrade() -> None:
    for statement in [
        "DROP FUNCTION IF EXISTS public.provision_tenant(UUID) CASCADE",
        "DROP FUNCTION IF EXISTS public.deprovision_tenant(UUID) CASCADE",
        "DROP FUNCTION IF EXISTS public.list_tenants_for_invariants() CASCADE",
        "DROP POLICY IF EXISTS tenant_invariant_admin_read ON public.tenants",
        "ALTER TABLE public.chunk_entities OWNER TO rag_migrator",
        "ALTER TABLE public.document_chunks OWNER TO rag_migrator",
        "ALTER TABLE public.tenants DROP COLUMN IF EXISTS deprovisioned_at",
        "REVOKE ALL ON SCHEMA public FROM rag_provision_owner",
        (
            "REVOKE ALL ON public.tenants, public.api_keys, public.audit_events "
            "FROM rag_provision_owner"
        ),
    ]:
        op.execute(statement)
