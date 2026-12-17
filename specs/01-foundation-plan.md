# Implementation Plan: Foundation Slice

Status: Draft for human review (Phase 2: Plan). No implementation begins until
approved; Phase 3 task breakdown follows.

Spec: `specs/01-foundation-slice.md`
Project spec: `specs/00-project-spec.md`
Authority: `rag-verification/DECISIONS.md`

---

## Overview

Build the foundation for the Hybrid RAG platform: pinned local stack, explicit
database role boundaries, Alembic base schema with forced RLS and no default
partition, atomic tenant provisioning functions + CLI, API-key auth resolver
with `/me` and invariant-checking `/health`, metrics/audit/logging foundations,
and integration tests proving provisioning, isolation, pool reuse safety, audit
append-only behavior, and `EXPLAIN` partition/BM25 index use. No ingestion,
retrieval, generation, or frontend in this slice.

Implementation method: spec-driven and evidence-based. Each task has acceptance
criteria and a verification command; release-gate runs write an evidence summary
under `evidence/`.

---

## Architecture Decisions Applied

- Roles: `rag_app` (runtime, non-superuser/non-owner/no BYPASSRLS),
  `rag_migrator` (migrations only, non-superuser/no BYPASSRLS),
  `rag_provisioner` (CLI login, only EXECUTE on SECURITY DEFINER functions),
  `rag_provision_owner` (non-login function owner), superuser bootstrap only.
- Tenant context: transaction-local `set_config('app.tenant_id', $tenant_id,
  true)` in the same transaction as tenant-scoped queries; no tenant from
  request bodies.
- Partitioning: `document_chunks` LIST partitioned by `tenant_id`, UUID-derived
  partition names, HNSW index per partition, one BM25 index declared on parent
  (0.24.1 auto-attaches child BM25 indexes), no default partition, no direct
  child grants for `rag_app`, defensive RLS on partitions.
- Auth: per-tenant API keys, hashed SHA-256, resolver behind `AuthPrincipal`
  interface; JWT replaceable later.
- Observability: structured log redaction, `audit_events` append-only with
  trigger protection, `/metrics` bounded labels.
- Worker model documented in spec (synchronous Celery task boundary; explicit
  per-process event-loop/engine lifecycle if async services reused). Worker
  implementation itself belongs to the ingestion slice.
- Evidence convention: committed markdown summary under `evidence/` with commit
  hash and no secrets/environment values; raw CI outputs remain CI artifacts.
- CLI entry point: `python -m app.cli provision|deprovision|verify-invariants`.

---

## Dependency Graph and Sequence

```
T1 Repo scaffold + tooling
 ├── T2 Compose pins + bootstrap script + high-risk ParadeDB/pg_search spike
 │     ├── T3 Backend core (config, DB session, tenant context)
 │     │     └── T6 API auth (/me), /health, /metrics wiring
 │     ├── T4 Models + Alembic base schema/RLS/policies
 │     │     ├── T5 Provisioning functions + CLI (+ audit)
 │     │     │     └── T7 Integration test harness + security/isolation/EXPLAIN tests
 │     │     └── T6 (also depends on T4)
 │     └── T8 CI scripts/workflow + evidence summary + runbook stubs (depends T1, T7)
```

Bottom-up rationale:
- T2 is first after scaffold because pinning and verifying ParadeDB
  0.24.1/PG16 digest and `pg_search` behavior is the highest-risk unknown; fail
  fast.
- T3 and T4 can run in parallel after T2 (separate file areas; shared config
  contract fixed in T1/spec).
- T5 and T6 can run in parallel after T4/T3 respectively, with one integrator
  owning `app/main.py` changes if needed.
- T7/T8 are sequential after implementation because tests and CI must verify the
  actual contracts; however the harness skeleton can start alongside T3.
- Checkpoints after T2, T4/T5/T6, and T7/T8.

---

## Work Packages (to be broken into T-sized tasks in Phase 3)

### T1 — Repository scaffold and tooling

- Create `backend/pyproject.toml` (Python 3.12, uv, FastAPI, SQLAlchemy async,
  asyncpg, Alembic, pytest, ruff, mypy), package skeleton under `backend/app/`,
  `backend/tests/`, `.gitignore`, `.env.example`, root README pointer to specs.
- Define directory placeholders per project spec (`scripts/`, `tests/fixtures/`,
  `docs/runbooks/`, `evidence/`); add `.gitkeep` where needed.
- Acceptance: `uv sync` (or lock) works; `ruff`, `mypy`, `pytest` targets exist
  and run (empty/placeholder tests allowed); no secrets in tree.
- Verify: `uv --directory backend sync && uv --directory backend run ruff check .`
  (and placeholder pytest).
- Depends: none. Scope: Medium (config + skeleton).
- Risk note: lockfile must be committed; don't add unused deps.

### T2 — Compose pins, bootstrap script, and ParadeDB spike

- Pin ParadeDB 0.24.1 for PostgreSQL 16 by digest in `compose.yaml`; add Redis
  with auth and MinIO with private bucket setup; local `.env.example`.
- Write `scripts/bootstrap-db.sh` creating database, extensions (`vector`,
  `pg_search`), and roles (`rag_app`, `rag_migrator`, `rag_provisioner`,
  `rag_provision_owner`) idempotently; superuser credentials only for bootstrap.
- Run a spike against the pinned image: confirm extension availability,
  `CREATE TABLE ... PARTITION OF`, HNSW index creation, and that ParadeDB
  0.24.1 accepts a documented `USING bm25` index on the partitioned parent and
  auto-attaches child BM25 indexes; record exact digest and observed SQL
  behavior in evidence notes.
- Acceptance: `docker compose config` passes; stack healthchecks pass; bootstrap
  rerun is idempotent; `pg_roles` shows role attributes as specified.
- Verify: `docker compose up -d paradedb redis minio && docker compose ps` plus
  bootstrap script exit 0 twice and `psql` role query output recorded.
- Depends: T1. Scope: Medium/High risk (early spike).

### T3 — Backend core config, DB session, tenant context, observability base

- `app/core/config.py` (pydantic settings; `ENV=production` rejects
  `EVAL_LOG_QUERIES=true`; required DB/Redis/MinIO secrets from env; fail fast).
- `app/core/db.py`: async engine/session factory; dependency opening a
  transaction and executing `set_config('app.tenant_id', ... true)`; helper
  ensuring no tenant context outside transaction; test/unit helpers.
- `app/observability/logging.py` redaction helper/formatter; metrics registry
  with bounded labels; audit helper skeleton with fail-closed behavior.
- Acceptance: unit tests for config production rejection, redaction (no
  answer/document content/API key/authorization fields), metrics label guard,
  and tenant context transaction-local behavior.
- Verify: `uv --directory backend run pytest tests/unit -q` and
  `uv --directory backend run mypy app`, `ruff check`.
- Depends: T1 (conceptually T2 for env vars, can start once config contract is
  fixed). Scope: Medium.

### T4 — Models, migration, RLS, base schema

- SQLAlchemy models for tenants, api_keys, audit_events, documents,
  document_attempts, document_chunks (partitioned parent), chunk_entities with
  constraints/checks/indexes per spec.
- Alembic `0001_foundation` migration creating extensions-assumed tables,
  tenant RLS policies (`ENABLE` + `FORCE` ROW LEVEL SECURITY), append-only audit
  trigger/privileges, unique `(tenant_id, content_sha256)`, no default
  partition, indexes `(tenant_id, type)` and GIN on normalized entities.
- Ensure migrations run as `rag_migrator`; no superuser in app path.
- Acceptance: `alembic upgrade head` succeeds twice (idempotent/no downgrade
  surprise); schema assertions pass; RLS enabled/forced on all tenant tables;
  `rag_app` grants limited appropriately.
- Verify: integration test against pinned container querying catalogs
  (`pg_class.relrowsecurity`, `pg_policies`, `pg_roles`) and applying migration.
- Depends: T2 (pinned DB), T1. Scope: Medium; coordinate shared config with T3.

### T5 — Provisioning functions and CLI

- SECURITY DEFINER functions owned by `rag_provision_owner`:
  `provision_tenant(uuid)` and `deprovision_tenant(uuid)` creating
  UUID-derived partition, HNSW cosine index, parent-declared BM25 auto-attached
  child index (do not create a second child BM25 index), insert tenant, mint
  first API key (hash + prefix, return plaintext once to caller), write audit
  event; deprovision drops partition and revokes keys. Execute granted only to
  `rag_provisioner` (revoke from PUBLIC).
- CLI `python -m app.cli provision --tenant-id <uuid>`,
  `deprovision --tenant-id <uuid>`, `verify-invariants`; plaintext key printed
  once only, never logged.
- Acceptance: provisioning two tenants yields partitions/indexes/keys; second
  provision no-op without duplicates; injected failure rolls back all objects;
  deprovision works and audits; unprovisioned insert fails loudly; CLI refuses
  to run as wrong role.
- Verify: integration tests in T7 plus CLI smoke output recorded.
- Depends: T4. Scope: Medium/High risk (privileges + dynamic DDL).

### T6 — Auth resolver, `/me`, `/health`, `/metrics`

- `AuthPrincipal` interface and API-key resolver (Bearer token hash lookup,
  revoked/missing → 401); unit tests for hash/verify/revoke; `GET /me` returns
  tenant/key metadata, never key.
- FastAPI app factory with `/health` role/partition invariant checks (fails
  unhealthy on superuser/BYPASSRLS connection or missing partitions) and
  `/metrics` minimal bounded-label registry; structured logging middleware with
  request id/tenant id/latency and no secrets/content.
- Acceptance: `/me` contract tests; health fails closed with unsafe role/
  partition; metrics exposes only bounded labels; startup fails on production
  `EVAL_LOG_QUERIES=true`.
- Verify: unit + integration tests and `ruff`/`mypy`; curl evidence for `/me`
  and `/health`.
- Depends: T3, T4, T5 (invariant checks use partitioning). Scope: Medium.

### T7 — Integration harness and security/isolation tests

- `scripts/integration-tests.sh --slice foundation`: starts isolated pinned
  containers (or uses compose test profile), applies migrations as migrator,
  provisions via provisioner, runs tests as rag_app/owner, tears down.
- Tests required by spec acceptance items 1–11: roles `pg_roles`, provisioning
  atomicity/no-op/rollback, unprovisioned insert fail, RLS isolation as app and
  non-superuser owner, direct child read denied, pool reuse no tenant leak,
  audit event creation/isolation/mutation denial, `EXPLAIN` partition pruning
  and BM25 index use, health/config/logredaction tests, `/me`.
- Acceptance: full foundation integration suite green against pinned images with
  recorded command output; if Docker/ParadeDB unavailable, test exits non-zero
  and evidence clearly marks unverified (never silently skips).
- Verify: `./scripts/integration-tests.sh --slice foundation` plus evidence
  summary under `evidence/`.
- Depends: T2–T6. Scope: split into harness task and individual gate test tasks
  in Phase 3.

### T8 — CI workflow, evidence scripts, runbook stubs

- CI workflow runs the same `scripts/check.sh`, unit and integration scripts as
  local; Docker-enabled integration job.
- Evidence script captures command, exit code, timestamp, commit hash (if repo
  has git), image digests; writes/updates summary markdown under `evidence/`.
- Runbook stubs under `docs/runbooks/`: bootstrap, provisioning, recovery
  placeholder; README docs for local dev.
- Acceptance: workflow file is valid and references existing scripts; gate
  script produces evidence summary with no secrets; nothing in
  `rag-verification/` modified.
- Verify: execute scripts locally; parse workflow syntax (actionlint if
  available or manual check); verify evidence summary content.
- Depends: T1, T7. Scope: Small/Medium.

---

## Checkpoints

### Checkpoint 1 — after T1–T2

- [ ] Repo scaffold and tooling run; no secrets committed.
- [ ] Compose uses pinned digests; stack healthchecks pass; bootstrap idempotent.
- [ ] ParadeDB 0.24.1 PG16 digest recorded and pg_search spike result documented.
- [ ] Review with human before schema work.

### Checkpoint 2 — after T3–T6

- [ ] Migrations apply/reapply; RLS forced; role grants verified.
- [ ] Provisioning/deprovisioning works atomically; CLI role checks work.
- [ ] Auth `/me`, `/health`, `/metrics` and config/logging tests pass.
- [ ] Unit/lint/type checks green; review before integration tests.

### Checkpoint 3 — after T7–T8

- [ ] Foundation integration suite green on pinned images (or explicit
      unverified failure evidence).
- [ ] Evidence summary committed under `evidence/`; CI scripts match local.
- [ ] Spec acceptance items 1–12 verified; human review closes the slice.

---

## Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| ParadeDB 0.24.1 PG16 image digest/architecture unavailable or BM25 index on partitions behaves differently | High | T2 spike before schema; verify digest and index DDL on pinned image; update spec/DECISIONS first if measurement contradicts; fail gate with evidence if unverified |
| `rag_provisioner` / SECURITY DEFINER ownership and dynamic partition DDL privilege pitfalls | High | Define roles/ownership in bootstrap; test `pg_roles`/grants and rollback in integration tests; keep function surface minimal |
| RLS on partitioned tables/direct child partition access behaves unexpectedly | High | Explicit catalog/behavior tests as `rag_app` and owner; revoke child grants; enable/force RLS on partitions; record observed behavior |
| Connection pool inheritance of session GUC or transaction mistakes | High | Transaction-local `set_config(..., true)` inside dependency; pool-reuse tests on commit and rollback; no session-level set_config |
| Superuser used accidentally by runtime/migrations | High | Separate env vars/roles per script; health check role assertions; tests assert roles |
| Docker unavailable in local/CI | Medium | Scripts fail loudly with clear message and record unverified evidence; do not mark gates green |
| Scope creep into ingestion/retrieval features | Medium | Slice spec out-of-scope list; defer tables/services; checkpoint reviews |
| Secret leakage in logs/evidence | Medium | `.env.example` only, log redaction tests, evidence script redacts env and checks fields |
| Test flakiness from shared dev stack | Medium | Integration script uses isolated containers/project name and teardown; fixed tenants per test run |

---

## Parallelization Opportunities (for Phase 3 packets)

Safe to parallelize after T2:
- T3 core backend and T4 models/migration (separate files; shared config
  contract fixed by spec). One integrator owns `app/main.py`.
- After T4: T5 provisioning CLI and T6 API auth/health can run concurrently;
  they touch different modules, with T6 consuming provisioning invariant helpers.
- T7 harness skeleton can begin alongside T3/T4; individual gate tests added
  after T5/T6.

Must be sequential:
- T1 → T2 (pins/bootstrap) before anything in T3–T6.
- T4 migration before T5 functions/tests that depend on tables.
- T5/T6 before T7 integration assertions and T8 evidence gates.

Work packet rule: one writer per file area; subagent reports command output;
main session verifies gates and integrates.

---

## Done Criteria for the Plan Phase

- [ ] Human reviews and approves this plan.
- [ ] Phase 3 task breakdown (`specs/01-foundation-tasks.md`) expands each work
      package into T-sized tasks with acceptance criteria, verification
      commands, dependencies, files, and size (no XL tasks).
- [ ] No implementation code before Phase 3 tasks are approved.
