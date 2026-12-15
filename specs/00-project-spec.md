# Spec: Hybrid RAG & NLP Extraction Platform — Project Specification

Status: Draft for human review (Phase 1: Specify). No implementation begins
until this spec and the first slice spec are approved.

Sources of truth:
- Architecture decisions: `rag-verification/DECISIONS.md`
- Revised PRD: `PRD & Solution Architecture_ Hybrid RAG & NLP Extraction Platform (Revised).md`
- Evidence baseline: `rag-verification/REPORT.md`

Method: spec-driven development and evidence-based completion. Every task maps
to acceptance criteria and a verification command; no task is complete without
command evidence.

---

## Assumptions to confirm before approval

1. **Repository layout:** monorepo with Python backend at `backend/`, Next.js
   frontend at `web/`, operational scripts at `scripts/`, tests at `tests/`,
   specs at `specs/`, docs/runbooks at `docs/`, Compose file at repo root.
2. **Python tooling and version:** Python 3.12 managed with `uv`
   (`pyproject.toml` at `backend/`), FastAPI + Uvicorn, SQLAlchemy 2 async +
   asyncpg, Alembic, Celery + Redis. `ruff` for lint/format, `mypy` for types,
   `pytest` for tests.
3. **Frontend tooling and version:** Node 24 LTS, TypeScript, Next.js App
   Router, Tailwind CSS, package manager `pnpm`.
4. **CI provider:** GitHub Actions workflows calling the same scripts that run
   locally (`scripts/check.sh`, `scripts/integration.sh`), with Docker available
   for integration tests against pinned ParadeDB/Redis/MinIO.
5. **Existing `rag-verification/` directory:** treated as the frozen evidence
   baseline. New tests live in the project test tree; harness scripts may be
   invoked but existing result files are not overwritten.
6. **Secrets for local dev:** local `.env` is git-ignored; `.env.example` lists
   variable names only. No real Groq/DB credentials committed.
7. **Out-of-scope services for the first build slice:** no production hosting
   provider selected yet; v1 target is single-host Docker Compose as recorded in
   `DECISIONS.md`.

---

## Objective

Build a multi-tenant hybrid RAG and document-intelligence platform for legal,
financial, and compliance workloads. Every answer is grounded in
parser-observed source locations, citations are validatable, and tenant
isolation is enforced at the database layer.

Users:
- Tenant end users uploading PDF/DOCX/text and asking questions with citations.
- Operators provisioning tenants, managing document lifecycle, and observing
  reliability/grounding metrics.
- Engineers who need measurable gates before release.

Success means:
- All six release gates in `DECISIONS.md` pass with recorded command evidence.
- v1 milestones delivered in order: core foundation and single-turn RAG, basic
  table extraction, entity-filter UI, multi-turn as the final milestone.
- No unverified claim from the original PRD presented as a fact; measured
  values replace targets.

---

## Tech Stack

Backend:
- Python 3.12, FastAPI, Uvicorn (2 workers in API container)
- SQLAlchemy 2 async + asyncpg in the API process
- Alembic migrations
- Celery workers + Redis broker
- Worker execution model (explicit):
  - FastAPI uses the async SQLAlchemy engine (asyncpg) and async services.
  - Celery task entry points are synchronous (`def`, not `async def`). Celery
    does not await coroutines natively.
  - Each worker process explicitly owns any async resources it uses: event loop
    creation/teardown and async engine/session lifecycle are managed per
    process (not per task), and connections are disposed on shutdown.
  - Where a sync task boundary calls shared async application services, the
    worker uses a single managed event loop per process (e.g.
    `asyncio.run(...)` of a long-lived loop or an explicit loop kept for the
    worker process lifetime) with no cross-loop reuse of async engines/pools.
  - Alternatively, worker data access may use a sync SQLAlchemy engine/session
    where that avoids an event loop entirely; either choice must be explicit
    and tested for pool cleanup and tenant-context rollback.
- bge-small-en-v1.5 (384 dims, 512-token window) via local ONNX/FastEmbed
- Xenova/ms-marco-MiniLM-L-6-v2 INT8 ONNX cross-encoder
- GLiNER ONNX CPU for entity extraction
- PyMuPDF, python-docx
- Groq API `openai/gpt-oss-20b` with streaming config from decisions

Data/infrastructure:
- ParadeDB 0.24.1 for PostgreSQL 16, pinned by digest in Compose
- pgvector HNSW + pg_search BM25 per tenant partition
- MinIO private bucket
- Redis with auth

Frontend:
- Next.js / React / TypeScript / Tailwind CSS
- Next.js server routes for BFF auth session and SSE proxy

Observability:
- Structured JSON logs
- Append-only `audit_events`
- Prometheus `/metrics` with bounded labels

---

## Commands

Commands are contracts for the build; they become runnable once scaffolding
exists. Every command must be non-interactive and safe to run in CI.

```bash
# Local stack
docker compose up --build -d
docker compose down -v

# Database bootstrap and migrations
./scripts/bootstrap-db.sh
uv --directory backend run alembic upgrade head

# Backend quality and tests
uv --directory backend run ruff format --check .
uv --directory backend run ruff check .
uv --directory backend run mypy backend/app
uv --directory backend run pytest tests/unit -q
./scripts/integration-tests.sh

# Frontend
pnpm --dir web lint
pnpm --dir web typecheck
pnpm --dir web test
pnpm --dir web build

# Release gates (evidence-producing)
./scripts/run-gates.sh
```

Command details for the first slice are specified in
`specs/01-foundation-slice.md`.

---

## Project Structure

```text
/
├── specs/                      # Approved specs and slice specs
├── docs/                       # Runbooks and operational docs
│   └── runbooks/
├── backend/
│   ├── pyproject.toml
│   ├── alembic.ini
│   ├── app/
│   │   ├── main.py             # FastAPI app factory and startup checks
│   │   ├── api/                # Routers: health, metrics, documents, ask, conversations
│   │   ├── auth/               # AuthPrincipal interface and API key resolver
│   │   ├── core/               # Settings, DB engine/session, transaction tenant context
│   │   ├── models/             # SQLAlchemy models and schema types
│   │   ├── services/           # Ingestion, parsing, chunking, retrieval, reranking, generation, citations
│   │   ├── workers/            # Celery app and tasks
│   │   └── observability/      # Structured logging helpers, metrics, audit writer
│   ├── migrations/             # Alembic versions
│   └── tests/                  # Backend unit/integration tests
├── web/                        # Next.js app (routes, API proxy, components)
│   └── src/
├── scripts/                    # Provisioning CLI, backup/restore, gate runners
├── deploy/                     # Dockerfiles and compose helpers (root compose.yaml)
├── tests/
│   ├── fixtures/               # Ingestion and evaluation fixtures
│   └── integration/            # Cross-service integration tests
├── rag-verification/           # Frozen evidence baseline from initial audit
├── compose.yaml                # Pinned local stack
├── .env.example                # Variable names only
└── DECISIONS.md -> rag-verification/DECISIONS.md
```

Frontend proxy routes live under `web/src/app/api/...` so the browser never
holds the API key or talks to FastAPI directly.

---

## Code Style

Example backend tenant-scoped transaction dependency (illustrative style;
final API may put this in `backend/app/core/db.py`):

```python
from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.principal import AuthPrincipal, get_principal
from app.core.db import get_session


async def tenant_session(
    principal: AuthPrincipal = Depends(get_principal),
    session: AsyncSession = Depends(get_session),
) -> AsyncSession:
    """Open one transaction and bind tenant context for its full lifetime."""
    async with session.begin():
        await session.execute(
            text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
            {"tenant_id": str(principal.tenant_id)},
        )
        yield session
```

Conventions:
- Python: full type hints, pydantic models at API boundaries, no tenant_id
  accepted from request bodies, no raw SQL string interpolation.
- Errors return structured JSON; never leak database details.
- Frontend: TypeScript strict, server-only code for API-key/session handling.
- Naming: snake_case Python, kebab-case routes/files in web, descriptive
  identifiers rather than abbreviations (`document_chunks` stays explicit).
- Prefer small pure functions for parsing/chunking/citation validation so they
  are unit-testable without database or network.

---

## Testing Strategy

Levels:
1. **Unit tests (`pytest` unit):** pure logic — sanitizer, citation validation,
   chunk/locator rules, Markdown table serialization, entity normalization,
   metrics helpers, auth resolvers, config validation. No external services.
2. **Integration tests (Docker Compose / pinned containers):** PostgreSQL with
   ParadeDB 0.24.1 PG16, Redis, MinIO. Test migrations, roles, RLS, partition
   pruning/BM25 index use via `EXPLAIN`, provisioning, leakage, ingestion
   replacement/deletion/idempotency, SSE auth/contract.
3. **Contract tests:** API responses/SSE event sequences; Next.js proxy retains
   auth header handling and does not expose API key.
4. **Gate harnesses:** exact-kNN recall benchmark, latency benchmark,
   grounding calibration/held-out evaluation, **not** run as ordinary unit tests;
   they produce recorded evidence files under a results directory with commit
   hash and environment details.
5. **Frontend tests:** component/unit tests for citation drawer and streaming
   state; one Playwright smoke path when UI exists.

Coverage expectation: no numeric percentage gate initially; every behavior in a
slice spec must have a test or an explicitly listed manual verification. Security
RLS/leak tests are mandatory and fail closed.

Test data: fixtures under `tests/fixtures/`; no production data or real secrets.
Integration tests create isolated tenants and clean up in teardown.

---

## Boundaries

Always do:
- Write/update the spec before implementing a behavior change.
- Keep acceptance criteria and verification commands attached to every task.
- Pass tenant context from the authenticated principal only and inside the same
  transaction as tenant-scoped queries.
- Run relevant tests and show evidence before claiming done.
- Update `DECISIONS.md` first when a measurement or discovery contradicts a
  recorded decision.

Ask first:
- Any schema migration beyond the approved slice spec.
- Adding a new dependency or changing pinned image/digest.
- Changing release gates, SLA targets, or scope boundaries.
- Changing CI configuration or secrets handling.
- Destructive database or object-storage operations outside test fixtures.

Never do:
- Commit secrets, tokens, `.env` files, or generated credentials.
- Read `tenant_id` from a request body or task payload as trusted identity.
- Use a superuser or `BYPASSRLS` role for application traffic.
- Log answer text, document content, API keys, authorization headers, or cookies.
- Use high-cardinality labels on Prometheus metrics.
- Overwrite or delete `rag-verification/` evidence files.
- Claim completion from an agent summary without command/test output.
- Present unverified PRD claims (latency, recall, "near-zero hallucination") as measured facts.

---

## Success Criteria

Project-level success is satisfied only when:

1. Every six release gates in `DECISIONS.md` has an executable command and
   recorded passing evidence on the pinned stack.
2. A tenant can be provisioned, uploads a fixture document, asks a question,
   receives a streamed grounded answer with valid citations, and opens/downloads
   the original through the authenticated proxy.
3. Cross-tenant leakage tests fail closed for all endpoints and direct partition
   access; unprovisioned inserts fail loudly.
4. The v1 milestone order is met and out-of-scope items remain excluded or
   documented.
5. Runbooks cover bootstrap, provisioning, backup/restore validation, recovery,
   and secret rotation.

## Resolved Decisions

1. `DECISIONS.md` stays in `rag-verification/`.
2. Evidence convention: committed markdown summary under `evidence/` with commit
   hash and no secrets/environment values; raw CI outputs remain CI artifacts.
