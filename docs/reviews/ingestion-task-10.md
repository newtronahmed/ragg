# Review: Ingestion Task 10 — worker tenant-resolution migration and helpers

- Date: 2026-12-24
- Branch: `ingestion/task-10-worker-db`
- Spec: `specs/02-ingestion-tasks.md` Task 10, `specs/02-ingestion-plan.md`,
  `specs/02-ingestion-slice.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass; no blocking or important findings

## Acceptance checks

- Functions created with exact names/signatures/results: processing `(uuid,uuid)
  -> uuid`, purge `(uuid) -> uuid`, sweep `(integer,integer) -> setof uuid`, all
  owned by `rag_provision_owner`, `SECURITY DEFINER`, fixed
  `search_path=pg_catalog, public`; no dynamic SQL; all table refs
  schema-qualified; parameters typed; validation error messages bounded and
  parameter-name only.
- Processing helper returns tenant UUID only for existing non-deleting document
  with matching attempt (attempt join matches composite FK tenant/document);
  purge helper returns tenant only for existing deleting document; sweep returns
  bounded oldest-first opaque document IDs for deleting rows older than
  threshold; no content/tenant columns returned.
- Owner has only narrow SELECT grants on documents/document_attempts and
  SELECT-only owner RLS policies (`current_user = 'rag_provision_owner'`);
  INSERT/UPDATE/DELETE privileges false; no non-SELECT owner policies. `rag_app`
  direct reads remain tenant-isolated (zero without context, exact per-tenant
  sets with context).
- Execute ACL revoked from PUBLIC and other roles; explicit non-owner ACL
  grantee set is exactly `{rag_app}`; `rag_app` can execute all three;
  `rag_provisioner` gets InsufficientPrivilegeError for all three; public execute
  ACL count 0. `rag_migrator` inherits owner-role privileges via documented
  bootstrap membership (pre-existing trusted migration role; see below).
- Migration runs as rag_migrator; downgrade clean (funcs/policies/app_grants
  3/2/3 -> 0/0/0, revision 0002, re-upgrade 3/2/3); `ingest-db` selector added
  preserving foundation selectors; full foundation suite otherwise green.
- Integration tests cover metadata/ownership/grants/policies/owner table
  privileges, behavior valid/mismatch/deleting/missing/null for both helpers,
  app RLS isolation for documents and attempts, stale sweep ordering/limits/
  threshold/fresh/non-deleting exclusion/bounds/failures.

## Minor findings and resolutions

| Observation | Action |
| --- | --- |
| Sweep staleness relies on writers bumping `documents.updated_at` when setting `deleting`; nothing enforced yet | Pinned explicit contract in Task 12 and Task 16 acceptance criteria: delete-mark and delete-error/status updates to `deleting` bump `updated_at = CURRENT_TIMESTAMP` |
| `rag_migrator` effective EXECUTE via bootstrap `rag_provision_owner` membership; `SET ROLE` owner read possible | Accepted pre-existing trusted migration-only role design (bootstrap grants owner role to migrator for migrations; non-superuser/no BYPASSRLS enforced); migration ACL itself only grants `rag_app` and tests prove provisioner refused/public none. Recorded runbook note for Task 25/DECISIONS audit clarity; no code change |
| Deprovisioned tenant processing helper can still resolve tenant for retained document; worker later fails at dropped partition | Accepted per current Task 10 plan contract; purge/sweep cleanup of deprovisioned tenant rows remains desirable; potential future spec-first `tenants.deprovisioned_at IS NULL` join if desired, not changed here |
| Attempts visibility assertion only excluded tenant B pending attempt | Tightened to exact equality with all three tenant A attempts plus explicit exclusion of both tenant B attempts; `ingest-db` reran 3 passed |
| Harness smoke hardcoded head migration revision | Updated expected `0003_ingestion_functions`; smoke reran 1 passed (pattern continues each future migration) |

## PR #17 review notes (2026-12-24)

- Scoped both owner RLS policies `TO rag_provision_owner` while keeping the
  `current_user = 'rag_provision_owner'` `USING` predicate; integration metadata
  assertion now verifies roles list contains only `rag_provision_owner`.
- Marked all three read-only helpers `STABLE` (`provolatile='s'`) with metadata
  assertion (`provolatile::text`), rejecting accidental writes by contract.
- Partial index `idx_documents_deleting_updated_at` for cross-tenant sweeper
  deferred as optional performance tuning follow-up (not needed for correctness
  at current scope).
- Re-ran `./scripts/integration-tests.sh --slice foundation --test ingest-db`
  -> **3 passed** (20.25s); `./scripts/check.sh` -> ruff/mypy clean, 249 unit
  tests passed.

## Verification evidence

- `./scripts/integration-tests.sh --slice foundation --test ingest-db` ->
  **3 passed** (initial and after attempts assertion tightening; final 20.25s
  after PR #17 policy/STABLE refinements).
- `./scripts/integration-tests.sh --slice foundation --test smoke` -> **1
  passed** after updating expected alembic revision.
- Full foundation integration run: 18 passed, only failure was the stale smoke
  revision assertion; fixed and smoke rerun green; all other foundation tests
  (roles/provisioning/isolation/pool/audit/api/explain/smoke) passed.
- Temporary pinned-stack downgrade/upgrade verification via Alembic:
  `after-upgrade funcs|policies|app_grants: 3|2|3`;
  `after-downgrade: 0|0|0`; `revision-after-downgrade:
  0002_provisioning_functions`; `after-reupgrade: 3|2|3`.
- `./scripts/check.sh` -> ruff format/check clean, mypy 31 files OK, **249 unit
  tests passed**.
- Evidence summary: `evidence/ingestion-task-10.md`.

## Follow-ups

- Task 12/16 must update `documents.updated_at = CURRENT_TIMESTAMP` whenever
  setting status to `deleting` (delete mark and delete-error path).
- Task 25 runbook should note `rag_migrator` trusted migration-only role
  membership residual privileges and worker helper usage.
- Task 14A/12 consume helper outcomes for process/purge/sweep flows.
