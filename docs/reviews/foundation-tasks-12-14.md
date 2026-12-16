# Review: Foundation tasks 12-14

- Date: 2026-12-16
- Range: branch `foundation/tasks-12-14-provisioning`
- Spec: `specs/01-foundation-tasks.md` Tasks 12-14, `specs/01-foundation-slice.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass after follow-up fixes; no blocking findings

## Round 1 findings and resolutions

| Severity | Location | Finding | Action |
| --- | --- | --- | --- |
| Should-fix | `0002_provisioning_functions.py` | Concurrent provisioning lacked serialization; both callers could race on tenant/partition | Added `pg_advisory_xact_lock(hashtextextended(p_tenant_id::text, 0))` in provision/deprovision; verified two concurrent psql calls -> one `created=true`, one no-op `created=false`, same key prefix/id, 1 tenant row, 1 audit event |
| Should-fix | `0002_provisioning_functions.py` | No-op provision checked only partition + active key, not indexes/RLS | Added checks for HNSW index, BM25 child index, enabled+forced RLS, tenant_isolation policy; dropped-index test raised `partial provisioning state: ... lacks HNSW index` |
| Should-fix | DECISIONS/slice spec | Ownership transfer of `document_chunks`/`chunk_entities` to `rag_provision_owner` and `list_tenants_for_invariants()` grant not recorded | Updated `rag-verification/DECISIONS.md` §2.2 and `specs/01-foundation-slice.md` Roles with ownership/membership rationale and invariant helper grant |
| Should-fix | `backend/tests/unit/test_invariants.py` | `partition_hnsw_missing` branch untested | Added BM25-only index test asserting only `partition_hnsw_missing`; added missing-partition test |
| Note | `backend/app/core/config.py` | Blank `GROQ_API_KEY` normalization untested / shared file deviation | Added unit test `GROQ_API_KEY="   "` -> None; evidence lists config change |
| Note | `0002_provisioning_functions.py` | Repeat deprovision wrote duplicate audit events | Made repeat deprovision for already deprovisioned tenant idempotent no-op with no new audit event (raises if partition still exists); documented in Task 12 acceptance |
| Note | `0002_provisioning_functions.py` | `list_tenants_for_invariants()` execute to rag_app lets active tenant IDs be enumerated | Accepted for health invariant checks; recorded in DECISIONS/slice Roles per Task 12 acceptance |
| Note | `invariants.py` | Inverse checks (orphan partitions / default partition) not in Task 13 acceptance | Deferred as optional hardening; default partition already prohibited and tested at migration/checker parent declaration level |
| Note | evidence transcript | `downgrade base` from head didn't show 0002 downgrade output explicitly | Ran explicit `alembic downgrade 0001` from head: functions count 0, owners restored to rag_migrator; appended raw transcript and re-upgraded to 0002 head |

## Verification evidence

- `./scripts/check.sh`: ruff format/check OK, mypy 14 files OK, pytest 49 passed
- `evidence/foundation-tasks-12-14.md` and `evidence/foundation-tasks-12-14-transcript.txt`
- Concurrency: two simultaneous provision calls for same tenant -> `created` t/f, 1 tenant row, 1 audit row
- Partial state: dropped HNSW index then provision no-op -> loud partial state error
- Deprovision: repeat call idempotent no-op; no extra audit
- Downgrade 0001 verified from 0002 head; re-upgrade to head succeeds
- CLI manual guard verified: rag_app credentials exit 1 with role message; `python -m app.cli --help` works; key printed once and redacted in evidence

## Round 2 re-review

- Verdict: pass; no remaining blocking/important findings.
- Verified advisory lock concurrency, no-op partial-state index/RLS checks, repeat
  deprovision idempotency, spec/DECISIONS ownership updates, new invariant/config
  tests, downgrade 0001 execution/re-upgrade, and updated transcript.
- Optional notes only: check for unrevoked keys in already-deprovisioned branch;
  show literal created values in transcript; namespace future advisory locks.

## PR #3 review notes (2026-12-16)

- Downgrade ownership restore: verified in `evidence/foundation-tasks-12-14-transcript.txt` via explicit `alembic downgrade 0001` as `rag_migrator` (functions 0, owners restored to `rag_migrator`, then upgrade head returns 0002 head); bootstrap grants `rag_provision_owner` to `rag_migrator` so ownership checks pass.
- Deprovision leaves `documents`/`document_attempts`/revoked key/tenant metadata rows for audit retention; Task 25 provisioning runbook updated to state this and document cleanup/GC expectations.
- `expected_partition_name` relies on canonical UUID text (asyncpg/uuid.UUID always returns canonical lowercase), no change needed.

## Follow-ups

- Integration tests Tasks 19-23 automate role grants, rollback atomicity, RLS isolation, pool reuse, audit immutability, and EXPLAIN gates.
- Task 25 runbook documents deprovisioned tenant semantics and repeat idempotency.
- Human/CODEOWNER review remains required for migration/role changes.
