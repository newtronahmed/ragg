# Foundation Tasks 09-11 evidence

- Date (UTC): 2026-12-16
- Branch: `foundation/tasks-09-11-schema`
- Slice: foundation
- Database: pinned ParadeDB 0.24.1 PG16 on 127.0.0.1:55432, DB `hybrid_rag_db`

## Task 09-10 — Models

Files:
- `backend/app/models/base.py`, `tenancy.py`, `documents.py`, `__init__.py`
- `backend/tests/unit/test_models_tenancy.py`, `test_models_documents.py`

Verified by unit metadata tests:
- `tenants`, `api_keys`, `audit_events`, `documents`, `document_attempts`,
  `document_chunks`, `chunk_entities` metadata exists.
- UUID primary keys; `api_keys.key_hash` unique; key_prefix/revoked_at/
  last_used_at/created_at; audit metadata JSONB, nullable actor_key_id; audit FKs
  `ON DELETE RESTRICT` (outlive tenants/keys, no cascade mutation path);
  unique `(tenant_id, content_sha256)`; status checks (document/attempt);
  nullable page_number, locator JSONB; `content` + `embedding_text` Text;
  `embedding` VECTOR(384); partitions declared `LIST (tenant_id)`;
  `idx_document_chunks_tenant_document` declared; entity offsets check,
  `(tenant_id,type)` index, GIN on normalized, composite chunk FK.

## Task 11 — Alembic setup and migration

Files:
- `backend/alembic.ini`, `backend/migrations/env.py`,
  `backend/migrations/versions/0001_foundation.py`

Migration fixes during implementation:
- Alembic env connects with `RAG_MIGRATOR_*` credentials via asyncpg and verifies
  `current_user = rag_migrator`, no superuser, no BYPASSRLS.
- Uses `engine.begin()` so role-verification SELECT and DDL commit atomically;
  an initial bare `connect()` caused rollback on connection close (verified and
  corrected before evidence run).
- Review follow-up fixes applied: audit FKs RESTRICT; `rag_app` has only
  column-level `UPDATE (last_used_at)` on `api_keys` (not whole-row update);
  explicit named FKs matching model naming convention; added
  `idx_document_chunks_tenant_document`; verified with fresh downgrade/upgrade.

### Command proof

```text
$ uv --directory backend run alembic downgrade base        # exit 0
$ uv --directory backend run alembic upgrade head          # exit 0 (fresh apply)
$ uv --directory backend run alembic upgrade head          # exit 0 (no-op)
$ uv --directory backend run alembic current
0001_foundation (head)
```

### Verbatim catalog transcript

Full verbatim psql transcript (queries + output) is committed at
`evidence/foundation-tasks-09-11-catalog.txt`. Key observed results:

- `alembic_version`: `0001_foundation`.
- Tables present (excluding PostGIS `spatial_ref_sys` from ParadeDB image):
  `alembic_version`, `api_keys`, `audit_events`, `chunk_entities`,
  `document_attempts`, `document_chunks`, `documents`, `tenants`.
- RLS: `relrowsecurity = t` and `relforcerowsecurity = t` on all seven tenant
  tables.
- 7 `tenant_isolation` policies using
  `NULLIF(current_setting('app.tenant_id', true), '')::uuid` (tenants uses
  `id`, others `tenant_id`), plus `api_key_auth_lookup` SELECT policy on
  `api_keys` using `app.lookup_key_hash`; full SQL definitions are in the
  transcript.
- Audit triggers: `trg_audit_events_no_update_delete` (BEFORE DELETE OR UPDATE
  FOR EACH ROW) and `trg_audit_events_no_truncate` (BEFORE TRUNCATE FOR EACH
  STATEMENT); function `prevent_audit_events_mutation` owned by `rag_migrator`.
- `document_chunks` parent indexes: `pk_document_chunks` UNIQUE
  `(tenant_id, id)`, `idx_document_chunks_bm25` BM25 `(id, content)` ON ONLY,
  `idx_document_chunks_tenant_document` btree `(tenant_id, document_id)` ON ONLY;
  no default partition; 0 child partitions at rest.
- `rag_app` table grants: SELECT tenants; SELECT api_keys; INSERT/SELECT on
  audit_events; SELECT/INSERT/UPDATE/DELETE on documents, document_attempts,
  document_chunks, chunk_entities; no UPDATE/DELETE/TRUNCATE audit_events;
  no child partition grants.
- `rag_app` column privileges on `api_keys`: SELECT all tested columns; UPDATE
  only `last_used_at = true`, while `key_hash`, `key_prefix`, `revoked_at`,
  `tenant_id` UPDATE = false.
- Audit FKs: `fk_audit_events_actor_key_id_api_keys` composite
  `(tenant_id, actor_key_id) -> api_keys(tenant_id, id)` and
  `fk_audit_events_tenant_id_tenants`, both `ON DELETE RESTRICT`;
  `uq_api_keys_tenant_id_id` and `uq_documents_tenant_id_id` support composite
  tenant-scoped document/key FKs.
- Composite document FKs: `fk_document_attempts_document_tenant` and
  `fk_document_chunks_document_tenant` both
  `FOREIGN KEY (tenant_id, document_id) REFERENCES documents(tenant_id, id)`;
  cross-tenant insert test failed with
  `violates foreign key constraint "fk_document_attempts_document_tenant"`.
- Auth lookup policy: 8th policy `api_key_auth_lookup` on `api_keys` for SELECT
  using exact transaction-local `app.lookup_key_hash`; verified unset context
  returns 0 rows and matching hash returns the key metadata row.
- Rolled-back transaction as `rag_migrator`: creating
  `document_chunks_partition_test PARTITION OF document_chunks` automatically
  created child BM25 index `document_chunks_partition_test_id_content_idx` and
  child btree index `..._tenant_id_document_id_idx`; rollback removed the child.
- Audit/RLS checks as `rag_migrator` (`rolsuper=f, rolbypassrls=f`): after
  setting local `app.tenant_id` and inserting tenant/audit row,
  `UPDATE audit_events` failed with `ERROR: audit_events is append-only`;
  unset-context insert failed with `ERROR: new row violates row-level security
  policy for table "tenants"`.

## Command output

```text
$ ./scripts/check.sh
21 files already formatted
All checks passed!
Success: no issues found in 11 source files
35 passed in 0.31s
```
