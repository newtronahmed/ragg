# Provisioning and deprovisioning runbook

Status: Active for local/v1 foundation stack.

The provisioning CLI is an administrative tool, not an HTTP endpoint. It uses
`RAG_PROVISIONER_DB_USER`/`RAG_PROVISIONER_DB_PASSWORD` from `.env` (or exported
environment) and refuses to run unless the database role is the non-superuser
`rag_provisioner` without `BYPASSRLS`.

## Provision a tenant

```bash
uv --directory backend run python -m app.cli provision \
  --tenant-id 11111111-1111-1111-1111-111111111111
```

The first successful call prints tenant/key metadata and the plaintext API key
**once** on stdout. Capture it in the approved secret store immediately; never
copy it into logs, tickets, chat, evidence files, or repository files. A second
provision call is an idempotent no-op: it returns the existing key id/prefix and
does **not** return the plaintext key.

What provisioning creates atomically:

- UUID-derived `document_chunks_tenant_<uuidhex>` LIST partition.
- Child HNSW index and the auto-attached child BM25 index.
- Child `(tenant_id, document_id)` btree index.
- Enabled+forced RLS and `tenant_isolation` policy on the child partition.
- `tenants` row, first API key hash (SHA-256) + non-secret prefix, audit event
  `tenant.provisioned`.
- A transaction-scoped advisory lock serializes concurrent calls; the loser
  observes the winner and returns a no-op.

No plaintext key is stored in the database or audit metadata. Child partitions
are owned by `rag_provision_owner` and no direct grants are given to `rag_app`.

## Deprovision a tenant

```bash
uv --directory backend run python -m app.cli deprovision \
  --tenant-id 11111111-1111-1111-1111-111111111111
uv --directory backend run python -m app.cli verify-invariants
```

Deprovision deletes dependent `chunk_entities`, detaches/drops the tenant
partition, revokes active API keys, sets `tenants.deprovisioned_at`, and writes
`tenant.deprovisioned` with the revoked-key count. Repeating deprovision for an
already deprovisioned tenant is an idempotent no-op with no extra audit event;
if a partition still exists in that state it raises loudly.

Retained after deprovision (intentional for audit/cleanup): `tenants` row with
`deprovisioned_at`, `documents` and `document_attempts` metadata rows, revoked
`api_keys`, and audit events. A tenant row cannot be deleted while audit events
exist because `audit_events` FKs are `ON DELETE RESTRICT`; audit history and
retained metadata require an explicit operations/GC plan (not in the foundation
slice). Re-provisioning a deprovisioned tenant fails loudly.

## Invariant checks

```bash
uv --directory backend run python -m app.cli verify-invariants
```

Checks current role safety, forced RLS on all tenant tables, parent BM25
declaration, active tenant partitions, child RLS, HNSW, and BM25 indexes; any
query error fails closed with a violation. Use it after bootstrap, migration,
provisioning, and deprovisioning.

`/health` exposes the same invariant result as safe violation codes only;
`/metrics` and `/health` must be reachable only from the internal network.

## Troubleshooting

- `role ... requires non-superuser rag_provisioner`: check the CLI environment
  uses the provisioner credential, not `rag_app`.
- `partial provisioning state`: do not repair silently; inspect partition,
  indexes, RLS/policy, and active key, then escalate. Re-provisioning cannot
  repair a partial state.
- `partial deprovisioned state`: a partition remains for a tenant already marked
  deprovisioned; investigate before manual cleanup.
- `tenant ... is deprovisioned`: create a new tenant; re-provisioning old IDs is
  intentionally unsupported.
