# Foundation Tasks 18-23 evidence

- Date (UTC): 2026-12-17
- Branch: `foundation/tasks-18-23-integration-gates`
- Slice: foundation
- Raw full-suite transcript: `evidence/foundation-tasks-18-23-transcript.txt`

## Task 18 - Integration harness and script

Files:
- `scripts/integration-tests.sh`
- `backend/tests/integration/conftest.py`
- `backend/tests/integration/test_harness_smoke.py`
- `scripts/bootstrap-db.sh` (`ENV_FILE` support so integration uses isolated env)
- `compose.yaml` (ParadeDB healthcheck now probes TCP `-h 127.0.0.1`, avoiding
  temporary-init-server false health before PostgreSQL accepts TCP)

Harness behavior verified:
- Checks `docker info`; missing Docker exits 3 with explicit unverified warning.
- Generates isolated temp env credentials and random free ports; separate
  Compose project (`ragg_integration_<pid>`); trap tears down volumes/network
  and temp env; optional `KEEP_INTEGRATION_STACK=1` debug flag.
- Starts pinned images, waits Docker healthy + TCP port readiness, runs bootstrap
  twice idempotently (verified both runs), migrates as `rag_migrator`, runs pytest
  `tests/integration`, supports `--test {roles,provisioning,isolation,pool,api,audit,audit-api,explain,smoke}` selectors.
- Full suite: `./scripts/integration-tests.sh --slice foundation` -> **16 passed**;
  individual selectors also passed during implementation.

## Task 19 - Role/bootstrap tests

`test_roles.py`: role attributes (non-superuser, no BYPASSRLS, no CREATEDB/
CREATEROLE, owner NOLOGIN), function privilege matrix (`rag_provisioner` execute
all three, `rag_app` only invariant helper, `rag_app` provision/deprovision false,
PUBLIC execute count 0), `rag_provisioner` no direct table rights, `rag_app`
direct provision call denied.

## Task 20 - Provisioning/provisioning failure tests

`test_provisioning.py` (6 tests): provision creates partition with HNSW, BM25,
btree indexes, owner/RLS/policy, audit event, 64-char SHA-256 key hash/prefix,
no plaintext key in audit; no-op second call; concurrent provisioning serialized
(created true/false, one key prefix/id/partition); induced tenant-insert trigger
failure rolls back tenant/partition/key/audit; deprovision drops partition,
revokes keys, marks deprovisioned, audit event, repeat idempotent, reprovision
fails; unprovisioned insert fails `no partition`, direct child read denied; CLI
provision/deprovision subprocess smoke (key length 64, partition removed).

## Task 21 - RLS isolation and pool reuse tests

- `test_rls_isolation.py`: seeded docs/attempts/chunks/entities via admin;
  tenant A context sees only A across all 7 tenant tables; unset context sees 0
  rows everywhere; non-superuser migrator (super=false, bypassrls=false) forced
  RLS only tenant B rows.
- `test_pool_reuse.py`: SQLAlchemy engine pool_size=1; transaction-local GUC
  visible inside; empty after commit; next session reuses same backend PID and
  sees empty context and 0 documents; rollback path also clears context.

## Task 22 - Audit/API contracts

- `test_audit.py`: provision/deprovision audit events; tenant-isolated reads as
  `rag_app`; UPDATE/DELETE/TRUNCATE denied by privilege; migrator trigger rejects
  UPDATE/DELETE/TRUNCATE with `append-only` (uses transaction rollback).
- `test_api_contracts.py`: real `httpx.ASGITransport` app: `/me` 401 missing,
  200 valid metadata no raw key, `last_used_at` updated; `/health` 200 with valid
  active tenant; `/metrics` Prometheus series for `/me` (4xx/2xx) and `/health`
  with forbidden ID labels absent; revoked key -> 401; rogue active tenant
  without partition -> `/health` 503 `partition_missing` (no tenant id leakage);
  cleanup rogue -> 200. API-key column privileges: only `last_used_at` UPDATE
  true; key_hash/revoked_at/tenant_id/key_prefix UPDATE false; key_hash SELECT true.

## Task 23 - EXPLAIN partition pruning / BM25 index tests

- `test_explain.py`: seeds chunks for two tenants via admin; vector query plan
  contains target partition and not other; for `|||` and `@@@` parent BM25 query
  plan contains target partition only, ParadeDB Base Scan, child BM25 index (or
  bm25), and parent query returns only target content.

## Command output

```text
$ ./scripts/integration-tests.sh --slice foundation
...
integration-tests: alembic upgrade head
integration-tests: running pytest tests/integration
................                                                         [100%]
16 passed in 4.59s
```

Review follow-up polish: key-length assertions no longer embed raw keys,
forced-RLS owner unset-context zero-row assertions added, admin health role
violation test added, cleanup failures warn without masking test failures,
bootstrap project-target comment added, and companion `rag_app` EXPLAIN checks
inside tenant-context transaction added for vector partition pruning + BM25
child index use. Final runs: unit 70 passed; full integration 16 passed in
2.55s (explain selector re-verified after the companion check).

Unit/lint/type (`./scripts/check.sh`): ruff format/check OK, mypy 21 source files
OK, pytest 70 passed (1 upstream Starlette httpx deprecation warning).
