# Foundation Slice — Task Breakdown

Status: Draft for human review (Phase 3: Tasks). No implementation begins until
approved.

Spec: `specs/01-foundation-slice.md`
Plan: `specs/01-foundation-plan.md`
Project spec: `specs/00-project-spec.md`
Authority: `rag-verification/DECISIONS.md`

Rules for every task:
- Only mark complete with command output as evidence.
- If implementation discovers a needed contract change, update the spec first.
- No task should touch more than ~5 files or be XL. Shared files are owned by
  the task listed; later tasks may modify them only at explicit integration
  points noted below.
- Commands use `uv --directory backend ...` from repo root.

Task sizes: XS (1 file), S (1–2), M (3–5).

---

## Phase A — Repository and stack pins

### Task 01: Backend Python project scaffold

**Description:** Create the backend Python package and tooling configuration so
unit tests, lint, and type checks run before any product code exists.

**Acceptance criteria:**
- `backend/pyproject.toml` targets Python 3.12 and declares FastAPI, Uvicorn,
  SQLAlchemy async, asyncpg, Alembic, pydantic-settings, pgvector, pytest,
  pytest-asyncio, ruff, mypy (plus standard test deps) with a committed
  `uv.lock`.
- `backend/app/__init__.py` exists; placeholder test exists under
  `backend/tests/unit/` so pytest returns success.
- `ruff format --check`, `ruff check`, `mypy app` (run from `backend/`), and placeholder
  pytest all pass.

**Verification:**
- `uv --directory backend sync`
- `uv --directory backend run ruff format --check .`
- `uv --directory backend run ruff check .`
- `uv --directory backend run mypy app`
- `uv --directory backend run pytest tests/unit -q`

**Dependencies:** None

**Files likely touched:** `backend/pyproject.toml`, `backend/uv.lock`,
`backend/app/__init__.py`, `backend/tests/unit/test_placeholder.py`,
`backend/.python-version`

**Estimated scope:** S

---

### Task 02: Repository hygiene and directory skeleton

**Description:** Add git hygiene, env variable names, and placeholder
directories matching the project structure without committing secrets.

**Acceptance criteria:**
- `.gitignore` excludes `.env`, `__pycache__`, `.venv`, node artefacts, local
  evidence raw outputs, and Python caches; does not ignore `uv.lock`.
- `.env.example` lists variable names only with safe placeholder values and
  comments for DB host/port/user/password/db, `rag_*` roles, Redis/MinIO
  credentials, `GROQ_API_KEY`, `ENV`, `EVAL_LOG_QUERIES=false`.
- `README.md` points to PRD, decisions, specs, and local command table.
- Placeholder dirs exist with `.gitkeep`: `scripts/`, `docs/runbooks/`,
  `tests/fixtures/`, `evidence/`, `web/`.

**Verification:**
- `git status --short` (if repo initialized) shows no secrets; inspect
  `.env.example` contains names only; `ls` directories exist.

**Dependencies:** None

**Files likely touched:** `.gitignore`, `.env.example`, `README.md`,
directory `.gitkeep` files

**Estimated scope:** S

---

### Task 03: Compose stack with pinned images

**Description:** Create local Compose stack for ParadeDB 0.24.1 for PostgreSQL
16 pinned by digest, Redis with authentication, and MinIO with private-bucket
configuration. API/worker/web services are added in later slices or stubbed
only if needed for health.

**Acceptance criteria:**
- `compose.yaml` references `paradedb/paradedb:0.24.1-pg16@sha256:<digest>` (exact
  digest verified from registry during implementation) and pinned Redis/MinIO
  images; all service ports bind to internal/expected local addresses.
- Healthchecks exist for `paradedb`, `redis`, `minio`.
- Environment values come from `.env`/Compose variable substitution; no
  credentials committed in `compose.yaml`.
- Redis requires auth; MinIO credentials supplied via env; MinIO console port
  loopback-only (127.0.0.1) in this local-only compose. Bucket creation is
  deferred to the ingestion slice and is documented as such in the slice spec.
- Image source note: official `minio/minio` Docker Hub images are no longer
  published (2026); the pinned MinIO image source requires explicit human
  approval recorded in evidence/DECISIONS before stack is considered accepted.

**Verification:**
- `docker compose config`
- `docker compose up -d paradedb redis minio && docker compose ps` until healthy

**Dependencies:** Task 02

**Files likely touched:** `compose.yaml`, `.env.example` (only if additional
variable names needed — coordinate with Task 02 owner)

**Estimated scope:** S

---

### Task 04: Bootstrap script for database, extensions, and roles

**Description:** Write idempotent bootstrap script run with superuser admin
credentials only to create the database, extensions (`vector`, `pg_search`),
and roles `rag_app`, `rag_migrator`, `rag_provisioner`, `rag_provision_owner`.
No tables or provisioning functions here.

**Acceptance criteria:**
- Script uses only `psql`/SQL and exits non-zero on failure.
- Roles created with correct attributes: `rag_app` and `rag_migrator` non-
  superuser, no BYPASSRLS; `rag_provisioner` login with no direct table rights
  (grants handled later); `rag_provision_owner` NOLOGIN; no passwords logged.
- Extensions created in application database; rerunning script is idempotent.
- `scripts/bootstrap-db.sh` readable and documented in `--help` usage comment.

**Verification:**
- Run script twice against fresh Compose stack; query `pg_roles` and
  `pg_extension`; record output in command evidence.

**Dependencies:** Task 03

**Files likely touched:** `scripts/bootstrap-db.sh`

**Estimated scope:** S

---

### Task 05: ParadeDB 0.24.1 / pg_search spike

**Description:** Fail-fast spike against the pinned image that verifies
partition creation, HNSW index creation, and documented ParadeDB 0.24.1
`USING bm25` behavior on the partitioned parent/partitions; test documented
operators `@@@` and `|||` and `pdb.score(id)` with a minimal table. Record
observed behavior.

**Acceptance criteria:**
- Scripted SQL (or script) creates a scratch partitioned table, child partitions,
  HNSW index, parent BM25 index using documented syntax, inserts fixture rows,
  runs both parent and direct-child BM25 queries and `EXPLAIN`.
- Observed behavior (parent BM25 declaration auto-attaching child BM25 indexes;
  pruning to child index; operator results) is recorded with PostgreSQL/extension
  versions, image digest, exact SQL, and any failure/ambiguity in
  `evidence/foundation-paradedb-spike.md`; no secrets.
- If BM25 behavior differs or is unsupported, document options and stop for
  human decision before Task 11/12; do not silently alter architecture.
- Observed result (2026-12-15): parent BM25 index created attached child BM25
  indexes for existing partitions and future `PARTITION OF` children; manual
  child BM25 index creation errored with `a relation may only have one USING
  bm25 index`; parent queries with `|||` and `@@@` pruned to the target child
  and used the attached child BM25 index.

**Verification:**
- Run spike script against pinned ParadeDB; show query results and `EXPLAIN`;
  evidence note exists.

**Dependencies:** Task 03

**Files likely touched:** `scripts/spike-paradedb.sh`,
`evidence/foundation-paradedb-spike.md`

**Estimated scope:** S (high uncertainty; may trigger spec update)

---

## Phase B — Backend core foundations

### Task 06: Config/settings with production guard

**Description:** Implement typed settings with required env vars and production
safety rules.

**Acceptance criteria:**
- `Settings` reads DB URL/component vars, Redis, MinIO, `ENV`, and
  `EVAL_LOG_QUERIES` (default false, accepts only true/false).
- Startup/config construction rejects missing required values and rejects
  `EVAL_LOG_QUERIES=true` when `ENV=production`.
- Unit tests cover defaults, invalid boolean, missing required env, and
  production rejection.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_config.py -q`
- `uv --directory backend run mypy app && uv --directory backend run ruff check .`

**Dependencies:** Task 01

**Files likely touched:** `backend/app/core/config.py`,
`backend/app/core/__init__.py`, `backend/tests/unit/test_config.py`

**Estimated scope:** S

---

### Task 07: Observability foundation (logging redaction + metrics)

**Description:** Implement logging configuration/redaction and a minimal
metrics registry with bounded labels; no HTTP wiring yet.

**Acceptance criteria:**
- Logging formatter/helper never emits answer text, document content, API keys,
  authorization headers, cookies; unit tests pass with sample sensitive fields.
- Metrics registry supports counters/histograms with an allow-list of bounded
  label names/values (endpoint, method, status_class, outcome, model); rejects/
  strips forbidden labels (`tenant_id`, `request_id`, `document_id`, key ids).
- Unit tests cover redaction and label guard.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_logging_redaction.py backend/tests/unit/test_metrics_labels.py -q`
- lint/mypy

**Dependencies:** Task 01

**Files likely touched:** `backend/app/observability/__init__.py`,
`backend/app/observability/logging.py`, `backend/app/observability/metrics.py`,
`backend/tests/unit/test_logging_redaction.py`,
`backend/tests/unit/test_metrics_labels.py`

**Estimated scope:** M

---

### Task 08: Database engine/session and transaction-local tenant context

**Description:** Create async engine/session factory and the FastAPI dependency
that opens a transaction and applies tenant context using transaction-local
`set_config` in the same transaction as tenant-scoped queries.

**Acceptance criteria:**
- Helper/dependency executes `SELECT set_config('app.tenant_id', :tenant_id, true)`
  exactly once inside the request transaction; never uses session-level
  `set_config(..., false)`.
- Missing tenant context fails closed before queries; rollback on exception.
- Unit tests verify SQL/parameter/transaction ordering and error path (using
  mocked session or real integration later).

**Verification:**
- `uv --directory backend run pytest tests/unit/test_tenant_context.py -q`
- lint/mypy

**Dependencies:** Task 01, Task 06

**Files likely touched:** `backend/app/core/db.py`,
`backend/tests/unit/test_tenant_context.py`

**Estimated scope:** S

---

## Phase C — Schema, models, migration

### Task 09: Tenancy/audit SQLAlchemy models

**Description:** Define models for `tenants`, `api_keys`, and `audit_events`
with constraints and indexes from the spec.

**Acceptance criteria:**
- Models define UUID primary keys, FK relationships, unique key hash,
  `key_prefix`, `revoked_at`, `last_used_at`, timestamps.
- `audit_events` model has tenant_id, actor_key_id nullable, action,
  target_type/id, metadata JSONB, created_at.
- Unit tests assert table names/columns/constraints in metadata.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_models_tenancy.py -q`
- lint/mypy

**Dependencies:** Task 01

**Files likely touched:** `backend/app/models/__init__.py`,
`backend/app/models/base.py`, `backend/app/models/tenancy.py`,
`backend/tests/unit/test_models_tenancy.py`

**Estimated scope:** M

---

### Task 10: Document/chunk/entity SQLAlchemy models

**Description:** Define models for `documents`, `document_attempts`,
`document_chunks` partitioned parent, and `chunk_entities` with status checks,
nullability, locator/entity JSONB, content/embedding_text text, and vector(384).

**Acceptance criteria:**
- Document status check includes pending/processing/indexed/failed/deleting;
  unique `(tenant_id, content_sha256)`; page_number nullable; locator JSONB;
  raw_text/normalized fields and indexes metadata.
- Model metadata declares `document_chunks` as partitioned by tenant LIST; no
  default partition in migration (asserted later).
- Unit metadata tests pass.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_models_documents.py -q`
- lint/mypy

**Dependencies:** Task 09

**Files likely touched:** `backend/app/models/documents.py`,
`backend/tests/unit/test_models_documents.py`

**Estimated scope:** S

---

### Task 11: Alembic setup and foundation migration

**Description:** Configure Alembic and write `0001_foundation` migration
creating base schema, parent BM25 index declaration on `document_chunks`
(observed 0.24.1 auto-attaches child BM25 indexes), RLS enabled/forced + tenant
policies, audit append-only trigger/privileges, grants for `rag_app` (including
no child partition direct grants), and expected indexes.

**Acceptance criteria:**
- Migration runs as non-superuser `rag_migrator`; rerunning `alembic upgrade
  head` is a no-op; no extension/role superuser operations inside migration.
- Parent BM25 index created once using documented DDL; no manual per-child BM25
  indexes; adding a child partition attaches a BM25 child index automatically.
- All tenant-scoped tables have RLS enabled + forced and policies based on
  `current_setting('app.tenant_id', true)`.
- `rag_app` has required DML/SELECT grants on parent tables, no direct child
  partition grants, cannot mutate audit rows; trigger rejects audit mutation.
- No default partition created.

**Verification:**
- Against Compose DB: `uv --directory backend run alembic upgrade head` twice;
  catalog query output recorded (tables, constraints, `pg_class.relrowsecurity`,
  `pg_policies`, triggers, grants).

**Dependencies:** Task 03, Task 04, Task 09, Task 10

**Files likely touched:** `backend/alembic.ini`, `backend/migrations/env.py`,
`backend/migrations/versions/0001_foundation.py`

**Estimated scope:** M

---

## Phase D — Provisioning and API surface

### Task 12: Provisioning SQL functions migration

**Description:** Add `0002_provisioning_functions` migration defining
SECURITY DEFINER `provision_tenant(uuid)` and `deprovision_tenant(uuid)` owned by
`rag_provision_owner`, with EXECUTE only to `rag_provisioner`; functions
create/drop UUID-derived partition, create HNSW index on the partition (do not
create a manual child BM25 index: parent BM25 declaration auto-attaches it),
insert tenant, mint first API key hash/prefix (return plaintext once),
revoke/drop on deprovision, write audit events; transactional rollback/no-op
behavior.

**Acceptance criteria:**
- Functions owned by `rag_provision_owner`; grants only EXECUTE to
  `rag_provisioner` (explicitly `REVOKE EXECUTE ... FROM PUBLIC` — PostgreSQL
  grants EXECUTE to PUBLIC by default); `rag_app` has no EXECUTE.
- Provisioning creates partition, HNSW index, tenant row, API key, audit event
  and results in the parent BM25 declaration's auto-attached child BM25 index;
  second provision is a no-op; concurrent provision serializes via
  transaction-scoped advisory lock keyed on tenant UUID and the waiter returns
  no-op; an induced failure rolls back all changes.
- No-op path verifies partition, HNSW index, BM25 child index, forced RLS and
  tenant_isolation policy; any missing piece raises partial-provisioning-state
  loudly instead of silently returning.
- Child partition has RLS enabled + forced and the same tenant_isolation policy
  applied in provisioning; no direct grants to rag_app on child partition.
- Does not attempt a second child BM25 index (which errors in 0.24.1).
- Deprovision drops partition, revokes keys, marks `tenants.deprovisioned_at`;
  writes audit; audit history remains and re-provisioning fails loudly.
- Repeat deprovision of an already deprovisioned tenant is an idempotent no-op
  with no extra audit event; if partition still exists in that state, raise.
- Keys are never stored plaintext in DB/audit.
- Provides `list_tenants_for_invariants()` SECURITY DEFINER helper returning
  active tenant ids (deprovisioned excluded) for the invariant checker; EXECUTE
  revoked from PUBLIC and granted only to `rag_provisioner` and `rag_app`.

**Verification:**
- `alembic upgrade head` then call functions as `rag_provisioner` in integration
  container; assert catalog objects, key hash, audit rows, rollback; exact SQL
  assertions later automated in Task 20. Initial verification may be SQL script
  output recorded.

**Dependencies:** Task 05, Task 11

**Files likely touched:** `backend/migrations/versions/0002_provisioning_functions.py`

**Estimated scope:** S/M (high security sensitivity)

---

### Task 13: Invariant checker service

**Description:** Implement pure/shared service returning structured violations
for role safety and tenant partition/index/RLS invariants; used by health and
CLI.

**Acceptance criteria:**
- Checks: current role is not superuser/BYPASSRLS; every active tenant
  (`deprovisioned_at IS NULL`, exposed via `list_tenants_for_invariants()`)
  has matching UUID-derived partition with HNSW + auto-attached child BM25
  index (and parent BM25 declaration exists); RLS enabled/forced on tenant
  tables; returns list of violations, fail-closed if query errors.
- Unit tests with mocked query results cover healthy and each violation.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_invariants.py -q`
- lint/mypy

**Dependencies:** Task 06

**Files likely touched:** `backend/app/services/__init__.py`,
`backend/app/services/invariants.py`,
`backend/tests/unit/test_invariants.py`

**Estimated scope:** S

---

### Task 14: Provisioning CLI entry point

**Description:** Implement `python -m app.cli` with `provision`, `deprovision`,
and `verify-invariants` subcommands, role guards, plaintext key output once to
stdout only.

**Acceptance criteria:**
- CLI parses required `--tenant-id` UUID for provision/deprovision; calls SQL
  functions; refuses when current DB role is not `rag_provisioner` for
  provision/deprovision (and verify-invariants behaves per spec).
- Plaintext key printed once to stdout; never logged; non-zero exit on error
  with safe message.
- Unit tests cover argparse/role guard/safe key output (mocked DB).

**Verification:**
- `uv --directory backend run pytest tests/unit/test_cli.py -q`
- `uv --directory backend run python -m app.cli --help`
- lint/mypy

**Dependencies:** Task 12, Task 13

**Files likely touched:** `backend/app/cli.py`,
`backend/tests/unit/test_cli.py`

**Estimated scope:** S

---

### Task 15: API-key hashing and AuthPrincipal resolver

**Description:** Implement API-key hashing (SHA-256), prefix generation,
constant-time verify, and `AuthPrincipal` resolver interface with API-key
implementation and revoked/missing key handling. Auth lookup must work before
`app.tenant_id` is known: use the `api_key_auth_lookup` RLS policy with a
transaction-local `app.lookup_key_hash` setting (set from the computed hash in
the auth transaction) and select only matching active key metadata; never grant
broad api_keys access or use a superuser or BYPASSRLS role.

**Acceptance criteria:**
- Hash deterministic; prefix non-secret; verify uses constant-time comparison;
  auth resolver transaction sets `app.lookup_key_hash` locally, queries
  api_keys via the auth lookup policy, returns tenant_id/key_id/prefix or raises
  401-equivalent for missing/malformed/revoked keys; no tenant id accepted from
  caller body.
- The auth query returns no row when lookup hash context is unset or incorrect.
- Interface typed for future JWT replacement.
- Unit tests cover valid, wrong, revoked, malformed, missing and unset lookup
  context; integration Task 22 tests real `/me` lookup.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_auth_resolver.py -q`
- lint/mypy

**Dependencies:** Task 01, Task 09

**Files likely touched:** `backend/app/auth/__init__.py`,
`backend/app/auth/principal.py`,
`backend/tests/unit/test_auth_resolver.py`

**Estimated scope:** S

---

### Task 16: FastAPI app factory, `/me`, request logging

**Description:** Create the ASGI app with settings startup guards, logging
middleware with request id/tenant/latency and redaction, and authenticated
`GET /me`.

**Acceptance criteria:**
- App factory loads settings; startup rejects production
  `EVAL_LOG_QUERIES=true`; dependency wiring uses async DB and resolver.
- `GET /me` requires valid Bearer key; returns tenant id, key id, key prefix;
  never returns key; 401 missing/revoked.
- Request logging has no secrets/content; unit/contract tests with dependency
  overrides pass.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_me_contract.py -q`
- lint/mypy

**Dependencies:** Task 06, Task 08, Task 15

**Files likely touched:** `backend/app/main.py`, `backend/app/api/__init__.py`,
`backend/app/api/me.py`, `backend/tests/unit/test_me_contract.py`

**Estimated scope:** M

---

### Task 17: `/health` and `/metrics` endpoints

**Description:** Add health endpoint wired to the invariant checker and
Prometheus-format `/metrics` endpoint wired to the bounded-label metrics
registry.

**Acceptance criteria:**
- `/health` returns 200 only when invariant checker reports no violations
  (role safe, partitions/indexes/RLS present); 503 with safe summary otherwise.
- `/metrics` exposes counters/histograms in Prometheus text format with only
  bounded labels; tests cover forbidden labels absent and expected series
  present.
- Unit/contract tests cover healthy, unsafe role, missing partition, metrics
  output.
- `app/main.py` updated only here for router wiring (coordinate with Task 16).

**Verification:**
- `uv --directory backend run pytest tests/unit/test_health_metrics.py -q`
- lint/mypy

**Dependencies:** Task 07, Task 13, Task 16

**Files likely touched:** `backend/app/api/health.py`,
`backend/app/api/metrics.py`, `backend/app/main.py`,
`backend/tests/unit/test_health_metrics.py`

**Estimated scope:** M

---

## Phase E — Integration harness and gate tests

### Task 18: Integration test harness and script

**Description:** Build `scripts/integration-tests.sh` that starts isolated
pinned containers, bootstraps, migrates as `rag_migrator`, provisions via
`rag_provisioner`, runs integration pytest markers/tests as appropriate roles,
and tears down. Missing Docker/pins must fail non-zero with clear message.

**Acceptance criteria:**
- Script can be run repeatedly; uses unique project name/containers; cleans up
  on success/failure (trap).
- Applies Task 04 bootstrap and Task 11 migration; exports env for different
  roles without printing secrets.
- Baseline one integration test executes and fails if prerequisite services are
  missing; no silent skip.

**Verification:**
- `./scripts/integration-tests.sh --slice foundation` runs and reports results.

**Dependencies:** Task 03, Task 04, Task 11, Task 12, Task 14, Task 16, Task 17

**Files likely touched:** `scripts/integration-tests.sh`,
`backend/tests/integration/conftest.py`

**Estimated scope:** M

---

### Task 19: Integration tests — roles and bootstrap

**Description:** Add integration tests proving role attributes, bootstrap
idempotency, and function privilege boundaries.

**Acceptance criteria:**
- `pg_roles` assertions: `rag_app`/`rag_migrator` no superuser/BYPASSRLS;
  `rag_app` cannot EXECUTE provisioning functions; `rag_provisioner` can EXECUTE
  only those; EXECUTE was revoked from PUBLIC (including migrator via owner
  membership); `rag_provision_owner` NOLOGIN; health role check rejects unsafe
  roles.
- Bootstrap script rerun idempotent test covered by harness.

**Verification:**
- `./scripts/integration-tests.sh --slice foundation --test roles`

**Dependencies:** Task 18

**Files likely touched:** `backend/tests/integration/test_roles.py`

**Estimated scope:** S

---

### Task 20: Integration tests — provisioning lifecycle and unprovisioned fail

**Description:** Test provisioning/deprovisioning, idempotency, rollback,
index creation, direct partition denial, and unprovisioned insert failure.

**Acceptance criteria:**
- Provision two tenants: partition, HNSW index, auto-attached child BM25 index
  (from parent BM25 declaration), API key (hash) and audit event exist; CLI
  provision/keys smoke works.
- Second provision same tenant no-op (no duplicate partition/key).
- Induced failure inside provisioning rolls back all changes.
- Deprovision drops partition/revokes keys/writes audit.
- Insert into `document_chunks` for unprovisioned tenant fails loudly.
- Direct reads from child partition as `rag_app` denied; child partition has RLS
  enabled + forced with the tenant_isolation policy.

**Verification:**
- `./scripts/integration-tests.sh --slice foundation --test provisioning`

**Dependencies:** Task 18

**Files likely touched:** `backend/tests/integration/test_provisioning.py`

**Estimated scope:** M

---

### Task 21: Integration tests — RLS isolation and pool reuse

**Description:** Test cross-tenant isolation under RLS as `rag_app` and as
non-superuser owner, fail-closed unset context, and no tenant GUC leakage on
pooled connection reuse.

**Acceptance criteria:**
- Tenant A context returns zero tenant B rows across tenant tables; unset
  context fails closed.
- Same isolation assertions using non-superuser forced-RLS owner role.
- After commit and rollback, pooled connection has no lingering
  `app.tenant_id`; next transaction cannot inherit prior tenant context.

**Verification:**
- `./scripts/integration-tests.sh --slice foundation --test isolation`

**Dependencies:** Task 18

**Files likely touched:** `backend/tests/integration/test_rls_isolation.py`,
`backend/tests/integration/test_pool_reuse.py`

**Estimated scope:** S

---

### Task 22: Integration tests — audit append-only and health/API contracts

**Description:** Test audit event creation/isolation/mutation denial and `/me`,
`/health`, `/metrics` contracts against real DB/roles.

**Acceptance criteria:**
- Provisioning/key/revocation actions produce audit events; tenant-scoped read
  isolation; `rag_app` cannot UPDATE/DELETE/TRUNCATE audit_events; trigger
  rejects mutation attempt.
- Real API-key `/me` works active and 401 revoked/missing; `/health` fails
  unsafe role/missing partition; `/metrics` expected series present bounded
  labels only.
- Production config rejects `EVAL_LOG_QUERIES=true` in startup test.
- `rag_app` can UPDATE only `api_keys.last_used_at` (column-level), not
  `key_hash`, `revoked_at`, `tenant_id`, or `key_prefix` (assert via
  `has_column_privilege`).

**Verification:**
- `./scripts/integration-tests.sh --slice foundation --test audit-api`

**Dependencies:** Task 18

**Files likely touched:** `backend/tests/integration/test_audit.py`,
`backend/tests/integration/test_api_contracts.py`

**Estimated scope:** M

---

### Task 23: Integration tests — EXPLAIN partition pruning and BM25 index use

**Description:** Create fixture rows per tenant and assert query plans use
target partition pruning and BM25 index, with vector branch using HNSW index
where applicable.

**Acceptance criteria:**
- `EXPLAIN` (and `ANALYZE` if safe) for vector query with explicit tenant
  predicate shows only target partition; parent BM25 query with documented `@@@`
  (and `|||`) and `pdb.score(id)` shows target partition and attached child BM25
  index use.
- Test fails loudly if ParadeDB behavior cannot be verified; no silent skip;
  test output recorded.

**Verification:**
- `./scripts/integration-tests.sh --slice foundation --test explain`

**Dependencies:** Task 18, Task 05 spike

**Files likely touched:** `backend/tests/integration/test_explain.py`

**Estimated scope:** S

---

## Phase F — Scripts, evidence, CI, docs

### Task 24: Gate scripts and evidence summary

**Description:** Add `scripts/check.sh`, `scripts/run-gates.sh`, and evidence
writer producing committed markdown summary under `evidence/` with command
names, exit codes, timestamp, commit hash when available, and pinned image
digest; excludes secrets/env values.

**Acceptance criteria:**
- `scripts/check.sh` runs formatting/lint/mypy/unit tests and exits non-zero on
  failure.
- `scripts/run-gates.sh --slice foundation` invokes unit + integration tests and
  writes `evidence/<date>-foundation-gates.md` containing command/result rows
  and commit/digest; no secrets or environment values.
- Scripts are non-interactive, documented in `--help` or header comments.

**Verification:**
- `./scripts/check.sh`
- Inspect generated evidence file (no secrets; exit failure propagate).

**Dependencies:** Task 18–Task 23

**Files likely touched:** `scripts/check.sh`, `scripts/run-gates.sh`,
`evidence/` summary output

**Estimated scope:** S

---

### Task 25: CI workflow and runbook docs

**Description:** Add GitHub Actions workflow using the same local scripts with
Docker available, and write foundation runbooks/README updates.

**Acceptance criteria:**
- `.github/workflows/ci.yml` valid YAML; invokes `scripts/check.sh` and
  `scripts/integration-tests.sh --slice foundation`; uploads raw logs as
  artifacts; doesn't use production secrets.
- `docs/runbooks/bootstrap.md`, `provisioning.md`, `recovery.md` document exact
  commands from specs, role separation, backup/restore stub status, and that
  tenant row deletion fails intentionally while audit rows exist because
  audit_events FKs are ON DELETE RESTRICT (deprovision drops partition/revokes
  keys, never deletes audit history); provisioning runbook also documents that
  deprovision retains `documents`/`document_attempts` metadata rows (and
  revoked keys/tenant row) for audit, plus the cleanup/GC expectations for
  those retained rows; no secrets.
- `README.md` updated with local quickstart commands and links to specs.

**Verification:**
- YAML parse check / `actionlint` if available; inspect workflow references;
  run local commands documented in README/runbooks.

**Dependencies:** Task 24

**Files likely touched:** `.github/workflows/ci.yml`,
`docs/runbooks/bootstrap.md`, `docs/runbooks/provisioning.md`,
`docs/runbooks/recovery.md`, `README.md`

**Estimated scope:** M

---

## Checkpoints

### Checkpoint 1 — after Tasks 01–05

- [ ] Tooling runs; Compose pinned and healthy; bootstrap idempotent; ParadeDB
      spike evidence recorded or blocker escalated.
- [ ] Human review before schema/API work.

### Checkpoint 2 — after Tasks 06–17

- [ ] Migrations/RLS/roles/provisioning/auth/health/metrics verified by unit and
      smoke checks; lint/mypy green.
- [ ] Human review before full integration gate.

### Checkpoint 3 — after Tasks 18–25

- [ ] All foundation acceptance items in `specs/01-foundation-slice.md` pass with
      recorded command output; evidence summary committed; CI matches local.
- [ ] Human review closes slice and triggers next slice spec.

---

## Parallelization Notes

After Task 05, safe parallel packets (one writer per file area):
- Packet A: Tasks 06, 07, 08 (core/observability; no schema files).
- Packet B: Tasks 09, 10 (models) then Task 11 (migration) sequential inside
  packet.
- After Task 11: Task 13 + 15 can run alongside Task 12 (different files).
- Tasks 16/17 wire `app/main.py`: keep sequential or assign one integrator.
- Tasks 19–23 each own separate test files and can run after Task 18.

Sequential blockers: 01→02→03→04→05; 09→10→11→12; 18→19–23; 24→25.
