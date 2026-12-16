# Foundation Tasks 12-14 evidence

- Date (UTC): 2026-12-16
- Branch: `foundation/tasks-12-14-provisioning`
- Slice: foundation
- Database: pinned ParadeDB 0.24.1 PG16 on 127.0.0.1:55432, DB `hybrid_rag_db`

Full verbatim command/catalog transcript: `evidence/foundation-tasks-12-14-transcript.txt`

## Task 12 - Provisioning SQL functions migration

Files:
- `backend/migrations/versions/0002_provisioning_functions.py`
- `backend/app/models/tenancy.py` (`deprovisioned_at`)

Verified by transcript and direct checks:
- `alembic downgrade base` -> `upgrade head` twice -> `alembic current` =
  `0002_provisioning_functions (head)`.
- Functions `provision_tenant(uuid)`, `deprovision_tenant(uuid)`,
  `list_tenants_for_invariants()` are `SECURITY DEFINER`, owned by
  `rag_provision_owner`.
- EXECUTE only for `rag_provisioner` (provision/deprovision/list) and
  `list_tenants_for_invariants` also for `rag_app` for future health checks;
  `rag_app` direct provision/deprovision EXECUTE = false; direct call fails
  `permission denied for function provision_tenant`.
- Provision call returns plaintext key once (`key_len=64`, `created=true`);
  second call is no-op (`plaintext_null=true`, `created=false`, same key id/prefix).
- `api_keys`: 64-char hash, 8-char prefix, no plaintext stored; audit metadata has
  only key_id/key_prefix; partition
  `document_chunks_tenant_cccc...` owner `rag_provision_owner`, RLS enabled +
  forced, `tenant_isolation` policy; indexes include HNSW, auto-attached BM25,
  and btree `(tenant_id, document_id)`.
- Provisioning grants `rag_provision_owner` needed schema/table privileges and
  transfers ownership of `document_chunks`/`chunk_entities` so the SECURITY
  DEFINER owner can create/detach partitions while preserving the
  `fk_chunk_entities_chunk` composite FK (verified in transaction).
- Deprovision drops partition (after deleting dependent `chunk_entities` rows
  and detaching), revokes API keys, marks `tenants.deprovisioned_at`, writes
  audit event `tenant.deprovisioned` with `revoked_keys` count; partition
  afterwards `NULL`; `list_tenants_for_invariants()` excludes deprovisioned
  tenants; re-provisioning a deprovisioned tenant raises loudly.
- `rag_app` can execute `list_tenants_for_invariants()` (returns active count 0
  after deprovision) but not provisioning functions.

## Task 13 - Invariant checker service

Files:
- `backend/app/services/invariants.py`
- `backend/tests/unit/test_invariants.py`

Checks implemented: current role not superuser/BYPASSRLS; all tenant tables
RLS enabled+forced; parent `USING bm25` index declaration exists; each active
tenant from `list_tenants_for_invariants()` has expected UUID-derived partition
with HNSW and auto-attached BM25 child indexes and child RLS enabled+forced; any
query error fails closed with `invariant_query_failed`.
Unit tests cover healthy and each violation plus fail-closed error (5 tests).
Verified against live DB via `python -m app.cli verify-invariants` before and
after deprovision (`invariants: ok`).

## Task 14 - Provisioning CLI

Files:
- `backend/app/cli.py`
- `backend/tests/unit/test_cli.py`
- `backend/app/core/config.py` (blank optional `GROQ_API_KEY` normalizes to None)

Verified:
- `python -m app.cli --help` lists provision, deprovision, verify-invariants;
  argparse validates UUID.
- CLI provision prints tenant/key metadata once and plaintext key only on first
  creation (transcript redacts `api_key=[REDACTED]`); second call shows no key.
- Wrong role guard verified manually: connecting with `rag_app` credentials exits
  1 with `error: provision/deprovision requires non-superuser rag_provisioner
  role without BYPASSRLS` (also unit-tested; function not called).
- CLI deprovision drops/revokes and prints safe summary; `verify-invariants`
  exits 0 on healthy and 1 with violation lines (monkeypatched unit test).
- `./scripts/check.sh`: ruff format/check OK, mypy 14 files OK, pytest 49 passed.

## Review follow-up fixes (2026-12-16)

- Added transaction-scoped advisory lock (`pg_advisory_xact_lock(hashtextextended(tenant_uuid, 0))`)
  in provision/deprovision; two simultaneous provision calls verified: one returned
  `created=true`, the other waited and returned `created=false` with same key id/prefix,
  exactly 1 tenant row and 1 audit event.
- No-op provision path now verifies partition, HNSW index, auto-attached child BM25
  index, enabled+forced child RLS, and `tenant_isolation` policy; a dropped HNSW
  index produced
  `ERROR: partial provisioning state: ... partition lacks HNSW index ...` instead of
  silent success.
- Repeat deprovision of an already deprovisioned tenant returns idempotently with no
  new audit event; if partition still exists in that state, raises.
- Ownership-transfer contract and `list_tenants_for_invariants()` EXECUTE grant recorded
  in `rag-verification/DECISIONS.md` §2.2 and `specs/01-foundation-slice.md` Roles.
- `alembic downgrade 0001` from head verified: functions count 0, table owners back
  to `rag_migrator`; then `alembic upgrade head` returns to `0002_provisioning_functions`.
- Added unit tests for `partition_hnsw_missing` and blank `GROQ_API_KEY` -> None.

## Known follow-ups

- Integration tests Task 19-23 will automate role/function privilege assertions,
  provisioning rollback/atomicity, RLS isolation, pool reuse, audit append-only,
  and EXPLAIN gates in the dedicated harness.
- Deprovisioned tenant rows remain for audit history and are excluded by
  `list_tenants_for_invariants()`; re-provisioning fails loudly.
