# Ingestion Task 10 evidence — worker tenant-resolution migration and helpers

- Date (UTC): 2026-12-24
- Branch: `ingestion/task-10-worker-db`
- Spec: `specs/02-ingestion-tasks.md` Task 10

## Changes

- `backend/migrations/versions/0003_ingestion_functions.py`:
  - `GRANT SELECT` on `public.documents`, `public.document_attempts` to
    `rag_provision_owner` plus SELECT-only owner policies
    `document_worker_owner_read` / `document_attempt_worker_owner_read`
    scoped `TO rag_provision_owner` with
    `USING (current_user = 'rag_provision_owner')`.
  - SECURITY DEFINER functions owned by `rag_provision_owner`, `STABLE`, fixed
    `search_path=pg_catalog, public`:
    `resolve_document_tenant_for_processing(document_id, attempt_id) -> uuid`,
    `resolve_document_tenant_for_purge(document_id) -> uuid`,
    `list_stale_deleting_documents(stale_after_seconds, max_rows) -> setof uuid`
    (validation: stale_after_seconds >= 0 else raise; max_rows 1..1000 else
    raise; deleting rows with `updated_at <= now - stale_after_seconds`, ordered
    `updated_at ASC, id ASC`, `LIMIT max_rows`).
  - Revoke PUBLIC/rag_provisioner/rag_migrator execute; grant execute only
    `rag_app`.
  - Downgrade drops functions CASCADE, policies, owner SELECT grant.
- `backend/tests/integration/test_worker_resolution.py`: 3 integration tests
  covering metadata/ownership/ACL/grants/owner privileges/SELECT-only policies,
  processing/purge behavior + app RLS isolation, stale sweep ordering/limits/
  validation failures.
- `scripts/integration-tests.sh`: added `ingest-db` selector preserving all
  existing selectors.
- `backend/tests/integration/test_harness_smoke.py`: expected migration head
  updated to `0003_ingestion_functions`.
- `specs/02-ingestion-tasks.md`: pinned Task 12/16 delete-mark contract to bump
  `documents.updated_at` when setting `deleting` (required by sweeper threshold).

## Verification

```text
$ ./scripts/integration-tests.sh --slice foundation --test ingest-db
integration-tests: alembic upgrade head
integration-tests: running pytest tests/integration/test_worker_resolution.py
...                                                                      [100%]
3 passed in 20.25s
exit 0

$ ./scripts/integration-tests.sh --slice foundation --test smoke
1 passed in 2.29s
exit 0

$ ./scripts/check.sh
65 files already formatted
All checks passed!
Success: no issues found in 31 source files
249 passed, 6 warnings in 7.45s
exit 0
```

Full foundation integration run (before smoke expectation fix): 18 passed; only
failure `test_pinned_stack_and_migrations_are_available` expected
`0002_provisioning_functions` while migration head is
`0003_ingestion_functions`; expectation fixed and smoke rerun green, all other
foundation tests remained green.

### Downgrade/upgrade verification (temporary pinned stack)

```text
after-upgrade funcs|policies|app_grants: 3|2|3
after-downgrade funcs|policies|app_grants: 0|0|0
revision-after-downgrade: 0002_provisioning_functions
after-reupgrade funcs|policies|app_grants: 3|2|3
```

- Behavior summary:
  - Processing helper resolves valid pending/indexed docs/attempts for tenant A
    and B; returns null for attempt from another document, unknown attempt/doc,
    deleting document (A/B), null args.
  - Purge helper resolves only deleting docs for tenant A/B; null for
    pending/indexed/unknown/null.
  - Sweeper returns oldest-first ids `[oldest_a, middle_b, newer_a]` at threshold
    300; excludes fresh deleting doc and old pending/indexed docs; handles
    max_rows 2/1; threshold 0 includes fresh deleting rows; raises bounded
    messages for invalid max_rows (0/-1/1001/null) and negative/null threshold.
  - As `rag_app`: zero visible documents/attempts without tenant context; exact
    tenant A/B sets with context; owner policies add no cross-tenant read
    capability.
  - ACL explicit non-owner execute grantee set is exactly `{rag_app}`; public
    execute ACL count 0; `rag_provisioner` call raises
    InsufficientPrivilegeError; owner SELECT privileges only (no
    INSERT/UPDATE/DELETE); owner role NOLOGIN/non-superuser/no BYPASSRLS.
## PR #17 review notes applied

- Owner RLS policies scoped `TO rag_provision_owner`; integration test asserts
  role array only `rag_provision_owner` and metadata asserts all helpers
  `provolatile='s'` (STABLE).
- Partial sweeper index deferred as optional performance tuning follow-up.
- Reran ingest-db after refinements: 3 passed in 20.25s.

- Review record: `docs/reviews/ingestion-task-10.md` (GLM-5.3-Flash: no
  blocking/important findings; updated_at contract pinned, attempts isolation
  assertion tightened; residual rag_migrator owner-membership and deprovisioned
  tenant processing behavior recorded as accepted/trusted-role/future notes).
