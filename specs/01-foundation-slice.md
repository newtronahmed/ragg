# Spec: Foundation Slice — Stack, Roles, Schema, Provisioning, Auth, Isolation

Status: Draft for human review (Phase 1: Specify). No implementation until
approved, then Phase 2 (Plan) and Phase 3 (Tasks) will follow in separate
artifacts.

Parent spec: `specs/00-project-spec.md`
Architecture authority: `rag-verification/DECISIONS.md`

---

## Assumptions to confirm for this slice

1. Compose runs on a developer machine with Docker; integration tests may start
   their own isolated containers using the same pinned images/digests rather
   than sharing the dev stack.
2. `docker compose` service names are `paradedb`, `redis`, `minio`, and later
   `api`, `worker`, `web`.
3. Bootstrap script uses local superuser admin credentials only for initial
   roles/database/extensions; runtime, migration, and provisioning roles are
   separate and non-superuser except the restricted provisioning functions.
4. The ParadeDB image digest is recorded in `compose.yaml`; exact digest value
   will be looked up and checked during implementation against the pinned
   0.24.1 PostgreSQL 16 image and written into the evidence file.
5. `rag_provision_owner` is a non-login role owning the SECURITY DEFINER
   provisioning functions; no login path exists for it.
6. The first slice includes the **base schema tables** and RLS policies needed
   for provisioning/auth/isolation; feature-specific ingestion and retrieval
   logic is implemented in later slices. Conversation tables may be added with
   the multi-turn milestone, not here.
7. Tests run under `backend/tests/` and top-level `tests/`; exact split will
   follow project structure once scaffolded.

---

## Objective

Deliver a working, testable foundation:

- A reproducible local stack (ParadeDB 0.24.1 PG16, Redis, MinIO) with pinned
  digests and no committed secrets.
- Database role model and bootstrap path implementing the three-role boundary
  plus restricted provisioning functions.
- Alembic base schema/migrations for tenants, API keys, documents, document
  attempts, document_chunks (partitioned parent), chunk_entities, and
  audit_events, with forced RLS on tenant-scoped tables.
- A tenant provisioning command that atomically creates a tenant, its
  UUID-derived LIST partition with HNSW and auto-attached child BM25 index, an
  API key, and an audit event; deprovision command; invariant checks.
- An `AuthPrincipal` interface and API-key resolver with revoked-key handling;
  a health endpoint that fails closed on unsafe role/partition state.
- CI scripts and integration tests proving provisioning atomicity, isolation,
  RLS with non-superuser roles, pool reuse safety, direct partition denial,
  audit append-only behavior, and `EXPLAIN` partition/BM25 index use.

Users: operators can provision and verify a tenant; API can authenticate a
request as a tenant; later slices can build ingestion and retrieval on a safe
tenant boundary.

---

## Tech Stack (slice-specific)

- PostgreSQL with ParadeDB 0.24.1 for PG16 (pinned digest)
- Redis 7 with auth; MinIO private-bucket configuration (bucket creation
  deferred to the ingestion slice; no init container in this slice).
- FastAPI + Uvicorn, SQLAlchemy async + asyncpg, Alembic
- Celery worker execution model: synchronous Celery task entry points (`def`);
  worker-owned event loop and async engine lifecycle per process with explicit
  shutdown/dispose (or a sync session path), never `async def` tasks relying on
  Celery to await them.
- Python 3.12 + uv, ruff, mypy, pytest
- Docker Compose for local/integration stack
- No frontend code in this slice (Next.js scaffold may be deferred to Phase 5)

---

## Commands

Planned contracts for this slice (must work after implementation):

```bash
# Stack
docker compose up -d paradedb redis minio
docker compose ps

# Bootstrap (superuser bootstrap only)
./scripts/bootstrap-db.sh

# Migrations (as rag_migrator)
uv --directory backend run alembic upgrade head

# Provision/deprovision CLI (as rag_provisioner)
uv --directory backend run python -m app.cli provision --tenant-id <uuid>
uv --directory backend run python -m app.cli deprovision --tenant-id <uuid>
uv --directory backend run python -m app.cli verify-invariants

# API
uv --directory backend run uvicorn app.main:app --host 0.0.0.0 --port 8000

# Tests / gates for this slice
uv --directory backend run ruff format --check .
uv --directory backend run ruff check .
uv --directory backend run mypy backend/app
uv --directory backend run pytest tests/unit -q
./scripts/integration-tests.sh --slice foundation
```

If command names change during implementation, update this spec first.

---

## Project Structure (files this slice creates/owns)

```text
compose.yaml
.env.example
scripts/
  bootstrap-db.sh
  integration-tests.sh
backend/
  pyproject.toml
  alembic.ini
  app/
    main.py
    api/health.py
    cli.py                      # provision / deprovision / verify-invariants
    auth/principal.py           # AuthPrincipal interface + API-key resolver
    core/config.py
    core/db.py                  # engine/session + transaction tenant context
    models/base.py
    models/tenancy.py           # tenants, api_keys, audit_events
    models/documents.py         # documents, document_attempts, document_chunks parent, chunk_entities
    observability/logging.py
    observability/audit.py
    observability/metrics.py    # minimal /metrics foundation
  migrations/
    env.py
    versions/0001_foundation.py
  tests/
    unit/                       # config, auth resolver, sanitizer-free tests
    integration/                # RLS, provisioning, EXPLAIN, pool reuse
tests/fixtures/                 # placeholder fixtures for slice tests (no ingestion yet)
```

Later slices add services, workers, retrieval, generation, Pydantic request
models beyond auth, and web.

---

## Contracts and Behavior

### Roles

- `rag_app`: login role; used by API runtime (and worker later). Non-superuser,
  non-owner, no `BYPASSRLS`; receives tenant-scoped RLS grants only; no direct
  grants on partition children.
- `rag_migrator`: login role; non-superuser, non-BYPASSRLS; owns schema and
  most tables and runs Alembic; member of `rag_provision_owner` so it keeps
  migration privileges after 0002 transfers `document_chunks` and
  `chunk_entities` ownership for partition DDL. Never serves HTTP/worker.
- `rag_provisioner`: login role for admin CLI only; no direct table rights;
  EXECUTE on provisioning/deprovision functions and
  `list_tenants_for_invariants()` only.
- `rag_provision_owner`: non-login role owning the SECURITY DEFINER
  provisioning/invariant functions and (from 0002) `document_chunks` and
  `chunk_entities` needed for partition DDL ownership checks; schema CREATE/USAGE
  and needed DML grants; forced RLS applies with transaction-local tenant context.
- Superuser: only bootstrap script creates roles/extensions/database and stores
  no app credentials.

### Schema (first slice)

- `tenants`: `id UUID PRIMARY KEY`, `name TEXT`, `deprovisioned_at TIMESTAMPTZ`,
  `created_at`, etc. Deprovision marks `deprovisioned_at`, drops the partition,
  and revokes keys; audit history remains and re-provisioning is not supported.
- `api_keys`: `id`, `tenant_id` FK, `key_hash` (unique), `key_prefix`,
  `revoked_at`, `last_used_at`, `created_at`.
- `audit_events`: append-only, tenant-scoped, as in DECISIONS §13.2; app can
  INSERT + SELECT, mutation rejected by privilege and trigger.
- `documents`: status enum/check including `pending`, `processing`, `indexed`,
  `failed`, `deleting`; unique `(tenant_id, content_sha256)`; error fields.
- `document_attempts`: status `pending|processing|failed|succeeded`; error.
- `document_chunks`: LIST partitioned parent by `tenant_id`; columns per
  DECISIONS §5.1 (including nullable `page_number`, `locator JSONB`,
  `entities JSONB`, `content TEXT`, `embedding_text TEXT`, `embedding vector(384)`).
- `chunk_entities`: relational table with raw_text and nullable normalized
  JSONB, indexes `(tenant_id, type)` and GIN on normalized.
- Base schema enables/forces RLS on all tenant-scoped tables and defines
  tenant-local policies using `current_setting('app.tenant_id', true)`.
- No default partition on `document_chunks`.

### Provisioning CLI contract

- `provision --tenant-id <uuid>`: one transaction via restricted function:
  - fail/no-op behavior for existing tenant: if already provisioned, returns
    existing state without duplicate partition/key; if a prior partial state
    somehow exists, fails loudly (no silent repair).
  - creates partition named from UUID hex;
  - creates HNSW cosine index on the partition; the attached child BM25 index
    exists automatically from the parent's BM25 declaration (do not create a
    second child BM25 index);
  - inserts tenant row and mints one API key; returns plaintext key once on
    stdout (or explicit output), never logs it;
  - writes audit event.
- `deprovision --tenant-id <uuid>`: drops partition and revokes keys; audit.
- `verify-invariants`: checks every tenant has partition and all expected
  indexes/RLS, `rag_app` role safety, and exits non-zero with details on failure.

### Auth and API in this slice

- `AuthPrincipal` interface: resolves an `Authorization: Bearer <key>` to
  `tenant_id`, key id, and rejects missing/malformed/revoked keys with 401.
- `GET /me`: authenticated endpoint behind the same resolver; returns the
  principal's tenant id and key id/prefix (never the key itself). Used as the
  key-validation contract for browser/API-key entry later.
- No endpoint accepts `tenant_id` from request body.
- `GET /health` reports basic status and fails non-200/ unhealthy if role
  invariants/partition invariants are violated (implementation may distinguish
  liveness vs readiness; health check must refuse healthy on unsafe role).
- `/metrics` minimal foundation with bounded labels (no tenant/request/doc IDs).
- Placeholder API must not provide feature endpoints not specified here.

### Audit, logging, metrics foundations

- Audit helper writes in same transaction as provisioning/key actions.
- Structured logging config forbids sensitive field serialization; unit tests
  cover redaction helper.
- `EVAL_LOG_QUERIES` config parsing default false; production (`ENV=production`)
  rejects true at startup.

---

## Testing Strategy and Acceptance Criteria

Every acceptance item must have a test or a recorded command check. Integration
tests run against pinned containers.

1. **Stack and pins:** `compose.yaml` uses pinned ParadeDB 0.24.1 PG16 digest,
   Redis and MinIO pinned; `docker compose config` OK; no secrets committed.
2. **Migrations:** `alembic upgrade head` as `rag_migrator` succeeds; tables,
   constraints, extensions, RLS policies exist; re-running is a no-op.
3. **Role boundaries:** `pg_roles` assertions prove `rag_app` and
   `rag_migrator` lack `SUPERUSER` and `BYPASSRLS`; `rag_app` cannot EXECUTE
   provisioning functions; `rag_provisioner` has only EXECUTE functions; no app
   config uses superuser.
4. **Provisioning:** provision two tenants; each has partition, HNSW index,
   auto-attached child BM25 index (from parent declaration), API key works;
   second provision is a no-op (same state, no duplicate);
   induced failure mid-function rolls back all rows/objects (no partial tenant or
   partition); deprovision drops partition/revokes keys and writes audit.
5. **Unprovisioned:** direct `INSERT` of a document_chunks row for an
   unprovisioned tenant fails loudly (no default partition).
6. **Isolation/RLS:** as `rag_app` with tenant A context, no tenant B rows in
   any tenant table; unset tenant context fails closed (zero rows or error);
   same test as non-superuser owner (`rag_migrator`) with forced RLS; direct
   child partition read as `rag_app` is permission denied.
7. **Pool reuse:** after request/transaction ends (commit and rollback), pooled
   connection has no lingering tenant GUC; next request cannot inherit prior
   tenant context.
8. **Audit:** provisioning/key/revocation actions produce audit events;
   tenant-scoped reads; `rag_app` cannot UPDATE/DELETE/TRUNCATE `audit_events`;
   mutation trigger rejects attempts.
9. **EXPLAIN:** for a provisioned tenant with fixture rows, `EXPLAIN` for vector
   query shows partition pruning; BM25 query shows target partition only and
   BM25 index use (per `DECISIONS.md` §3). If ParadeDB runtime behavior cannot be
   proven, the test fails or records an explicit unverified failure evidence
   file — not silently skipped.
10. **Health and config:** `/health` fails when role is superuser/BYPASSRLS,
    does not claim healthy when partition invariant missing; production config
    rejects `EVAL_LOG_QUERIES=true`; structured log redaction unit tests pass.
11. **Unit:** API-key hash/verify/revoke behavior, config parsing, role check
    helpers, audit helper fail-closed behavior; `/me` returns tenant/key metadata
    only for a valid active key and 401 for missing/revoked keys.
12. **Evidence:** each gate command writes command output/exit status to a
    recorded evidence artifact path determined in the Plan phase; CI runs the
    same commands.

---

## Boundaries

Always:
- Use transaction-local `set_config(..., true)` in the same transaction as
  tenant-scoped queries.
- Run migrations as `rag_migrator`; provisioning as `rag_provisioner`; runtime
  as `rag_app`.
- Pin ParadeDB image by digest; record exact image/digest in evidence.
- Write audit events in same transaction for provisioning/keys.
- Fail loudly on missing partitions/roles/context; never auto-create missing
  partitions in request paths.

Ask first:
- Changing role names, function ownership, or security-definer boundary.
- Changing pinned images/digests or adding dependencies.
- Adding schema objects beyond the slice table list (e.g., conversations).
- Changing how secrets are supplied locally/CI.

Never:
- Use superuser for API/worker runtime or routine provisioning.
- Accept tenant identity from request bodies or paths.
- Grant `rag_app` access to child partitions directly.
- Log API keys, authorization headers, document content, or query text by
  default.
- Skip integration tests when Docker/pins are missing; mark gate as unverified
  with evidence instead of green.
- Modify `rag-verification/` historical result files.

## Out of Scope for This Slice

- File upload/MinIO object handling and ingestion workers (later slice).
- Parsing, chunking, GLiNER, table extraction, embedding, retrieval, reranking,
  generation, SSE `/ask`.
- Conversation tables/API, document content endpoint, frontend/Next.js.
- Grounding dataset calibration and latency benchmarks.
- Production deployment/hardening; only local Compose scaffolding and repo
  scripts/runbook stubs needed for foundations.

## Resolved Decisions

1. CLI entry point: `python -m app.cli` with `provision`, `deprovision`, and
   `verify-invariants` subcommands.
2. Evidence convention: committed markdown summary under `evidence/` with
   commit hash and no secrets/environment values; raw CI outputs remain CI
   artifacts.
3. First slice includes authenticated `GET /me`.
4. Worker execution model is synchronous Celery task boundary with explicit
   per-process event-loop/engine lifecycle if async services are reused.
