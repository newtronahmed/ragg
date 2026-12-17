# Spec: Ingestion Slice — Upload, Storage, Worker Pipeline, Parsing/Chunking, Embeddings, Entities, Deletion

Status: Approved for planning (Phase 1 approved 2026-12-17, with the four
resolved decisions below). No implementation begins until the plan and task
breakdown are reviewed and approved.

Project spec: `specs/00-project-spec.md`
Foundation specs: `specs/01-foundation-slice.md`, `specs/01-foundation-tasks.md`
Architecture authority: `rag-verification/DECISIONS.md`
Evidence baseline: `rag-verification/REPORT.md`

---

## Assumptions to confirm before approval

1. **Scope boundary:** this slice delivers document upload/list/delete,
   MinIO private object storage, Celery ingestion workers, prose parsing and
   locators, prose chunking + truncation rules, bge embeddings, GLiNER entity
   extraction/normalization into `chunk_entities`, attempt/status lifecycle,
   idempotency, and the retryable deletion state machine.
2. **Deferred to later slices:** basic table extraction (v1 milestone),
   document content open/download endpoint, entity-filter UI, hybrid retrieval,
   reranking, generation/SSE, conversations, Next.js frontend, and app
   Dockerfile/Compose deployment services. `compose.yaml` remains the pinned
   infrastructure stack for local/integration tests.
3. **Worker model:** synchronous Celery task functions (`def`, never
   `async def`) use a synchronous SQLAlchemy engine/session (psycopg) and
   synchronous service functions; ONNX/FastEmbed/GLiNER inference is sync.
   API uses async SQLAlchemy + async storage adapter via threadpool. No event
   loop or async engine crosses the Celery boundary.
4. **Storage client:** S3-compatible client (boto3 sync, endpoint/credentials
   from settings) for MinIO local/CI; bucket private, ensured by an explicit
   bootstrap/startup helper; server-generated object key; no presigned URLs.
5. **Models:** bge-small-en-v1.5 via FastEmbed/ONNX (384 dims, 512-token
   window) and GLiNER ONNX CPU with fixed schema organizations, dates, monetary
   values, domain reference IDs. Model names/revisions are pinned in config;
   CI and the integration harness download the pinned revision into a
   content-keyed cache on first run with explicit failure (never a silent skip);
   unit tests inject deterministic fakes (resolved decision 1).
6. **Integration environment:** existing `scripts/integration-tests.sh`
   infrastructure (ParadeDB/Redis/MinIO) is extended only as needed; API/worker
   logic may run in-process against the isolated stack for gates, and worker
   redelivery/retry behavior is tested with Celery configuration/tasks without
   requiring a production deployment container. Any Dockerfile/Compose app
   services remain a later deployment slice.
7. **No OCR, no tables, no spreadsheets, no PDF/DOCX rendered page preview** in
   this slice.

---

## Objective

A tenant-authenticated user can upload a PDF, DOCX, or plain-text file and see
it processed asynchronously into parser-observed chunks, bge embeddings, and
GLiNER entities; duplicate uploads are idempotent; failed/scanned/corrupt files
fail loudly with zero usable chunks; deletes remove retrieval data immediately
and purge objects/database rows retryably. All tenant operations use the
authenticated principal and transaction-local tenant context; the worker
resolves tenant from the document id through a narrow controlled lookup, never
from the task payload.

Success:
- Upload/list/delete API contract implemented with authentication, RLS tenant
  isolation, audit events, and bounded-label metrics.
- Prose PDF/DOCX/plain-text ingestion produces chunks with real observed page
  numbers/locators, `content`/`embedding_text`, 384-dim embeddings, and
  `chunk_entities`.
- Idempotency, attempt lifecycle, transactional replacement, and deletion state
  machine verified by unit + isolated integration tests.
- Ingestion Gate 5 prose subset and relevant Gate 6 isolation checks pass.

---

## Tech Stack (slice additions)

- API: existing FastAPI app, async SQLAlchemy/asyncpg, `python-multipart` for
  uploads, S3 adapter using boto3 sync via `asyncio.to_thread`.
- Worker: Celery app/tasks + Redis broker, sync SQLAlchemy + psycopg engine,
  MinIO/S3 sync client.
- Parsing: PyMuPDF (PDF, per page), python-docx (DOCX), plain text; parser
  observed locations only, null page where no real page.
- Chunking/embedding: bge tokenizer-based prose chunks (~400 tokens, ~15%
  overlap, page-boundary split), FastEmbed `bge-small-en-v1.5` ONNX (384 dims).
- Entities: GLiNER ONNX CPU fixed schema; deterministic normalization only.
- Worker observability: worker task success/failure/retry metrics exposed via
  API `/metrics` (bounded labels only); structured logs redacted; audit events.
- Storage: MinIO private bucket, S3-compatible settings; no presigned URLs.

---

## Commands

Planned contracts (exact local invocation becomes runnable as tasks land):

```bash
# Infrastructure + bootstrap/migrate (existing)
docker compose up -d paradedb redis minio
./scripts/bootstrap-db.sh
uv --directory backend run alembic upgrade head

# Unit/lint/types
./scripts/check.sh

# Ingestion-specific integration selectors (extend harness)
./scripts/integration-tests.sh --slice foundation --test ingest-db
./scripts/integration-tests.sh --slice foundation --test ingest-api
./scripts/integration-tests.sh --slice foundation --test ingest-worker
./scripts/integration-tests.sh --slice foundation --test ingest-deletion
./scripts/integration-tests.sh --slice foundation --test ingestion-gate
./scripts/integration-tests.sh --slice foundation --test ingest-metrics

# Gate summary for this slice (Task 26 adds ingestion slice support)
./scripts/run-gates.sh --slice ingestion
```

If command names change, update this spec first.

---

## Project Structure (additions)

```text
backend/
  app/
    api/
      documents.py            # POST/GET/DELETE /documents endpoints
    storage/
      s3.py                   # bucket ensure, streaming upload/download/delete (S3/MinIO)
    core/
      sync_db.py               # sync psycopg engine/session, transaction-local tenant context
    ingestion/
      parsers.py              # PyMuPDF/python-docx/text parsing + observed locators
      chunking.py             # bge token-aware prose chunking, page boundaries
      embedding.py            # bge-small-en-v1.5 ONNX/FastEmbed wrapper
      entities.py             # GLiNER extraction + deterministic normalization
      pipeline.py             # pure/in-memory processing; no DB transaction held
      transitions.py          # pure attempt/document state transition rules
      lifecycle.py            # sync worker persistence: replacement, purge, failure, reprocess
    workers/
      celery_app.py           # sync task config: acks_late, visibility timeout, retries, beat
      tasks.py                # process_document; tenant lookup + context
      maintenance.py          # purge_document, sweep_deleting_documents
    observability/
      worker_metrics.py       # bounded Redis counters merged into API /metrics
    storage/
      bootstrap.py            # ensure_bucket entry point for harness/startup
    migrations/versions/
      0003_ingestion_functions.py  # narrow resolve_document_tenant helper/grants if needed
  tests/
    unit/                     # parser/chunker/embedding/entity/idempotency/state tests
    integration/              # upload/list/delete, worker DB+storage lifecycle, gate fixtures
tests/fixtures/ingestion/     # known PDF/DOCX/text/scanned/corrupt fixtures
```

No changes to frozen `rag-verification/` evidence.

---

## Contracts and Behavior

### 1. Upload API

- All document endpoints require auth via existing `get_current_principal`;
  `tenant_id` comes only from the principal and is set transaction-locally.
- `POST /documents` multipart upload accepts PDF, DOCX, plain text (content
  type/extension validation + bounded max size; reject unsupported/empty with
  structured error and audit `document.rejected`).
- Compute SHA-256 of bytes; if `(tenant_id, content_sha256)` exists, return that
  document without enqueueing/uploading a duplicate (idempotent; response marks
  existing). Race-safe on unique constraint; any orphan object from a lost
  race is cleaned up.
- New document: generate `document_id`; server-generated private object key
  (tenant/document scoped, never raw filename); stream to MinIO/S3; insert
  `documents` (status `pending`) + `document_attempts` (status `pending`) +
  audit `document.uploaded` in one DB transaction; enqueue Celery task only
  after commit with `{document_id, attempt_id}` (never tenant id).
- `GET /documents` lists only tenant-owned documents (RLS + principal):
  id, document_name, status (`pending/processing/indexed/failed/deleting`),
  error/delete_error safely surfaced, timestamps.
- `DELETE /documents/{id}` starts deletion state machine (below), returns 202;
  cross-tenant/unknown returns 404 without leaking existence.
- Upload/list/delete use bounded metrics and structured logs without content,
  names beyond safe identifiers, or credentials.

### 2. Worker task boundary and tenant lookup

- Celery tasks are synchronous `def` tasks; `acks_late=True`,
  `task_reject_on_worker_lost=True`, explicit Redis visibility timeout,
  bounded retries/backoff, failure after exhaustion marks attempt failed.
- Process task payload carries only `document_id` and `attempt_id`. Worker
  resolves tenant through a narrowly scoped `SECURITY DEFINER` helper
  (controlled grants, no superuser/BYPASSRLS app connection), sets
  transaction-local `app.tenant_id`, re-reads the document under RLS, and
  refuses if deleting/missing/attempt mismatch.
- No expensive work (MinIO fetch, parsing, chunking, GLiNER, embedding) occurs
  inside a database transaction.

### 3. Parsing and locators

- PDF: PyMuPDF page by page; `page_number` = observed PDF page; no fabricated
  pages. If extracted non-whitespace text is below configured minimum (scanned
  /image-only), mark attempt/document failed with `no extractable text` and
  zero chunks.
- DOCX: python-docx paragraphs; `page_number` null; structured locator
  paragraph range (e.g. `{type:"paragraphs", start:n, end:m}`).
- Plain text: single document; structured paragraph/section locator with null
  page number.
- Corrupt, unreadable, or unsupported files fail immediately with a bounded
  safe error and zero chunks (permanent failure, not retried). Scanned/
  image-only extraction failure is likewise a permanent failure; only transient
  infrastructure errors are retried with bounded backoff.
- Prose is split at page boundaries before chunking so no prose chunk spans
  two pages.

### 4. Chunking and embeddings

- Chunk budget ~400 tokens with ~15% overlap measured using the bge tokenizer;
  preserve sentence/paragraph boundaries; deterministic chunk IDs/order.
- `content`: complete parser-observed chunk text.
- `embedding_text`: bounded text sent to bge, truncated at 512-token ceiling
  when needed with a warning log; embedding computed from `embedding_text`.
- Embedding dimension 384, non-zero; batch/worker ONNX concurrency bounded and
  configurable; no GPU dependency.
- Chunks carry document_id/document_name/page_number/locator/entities JSONB and
  are inserted into the tenant's provisioned partition.

### 5. Entity extraction

- GLiNER only with fixed schema organizations, dates, monetary values, domain
  reference IDs (contracts/SKUs). BERT is not used.
- `raw_text` always preserved; deterministic normalization only:
  ISO date when unambiguous; `{amount, currency}` only when currency explicit;
  null otherwise. `chunk_entities` rows written in the same final transaction
  as chunks; `entities` JSONB remains populated.
- Offsets are character offsets in chunk `content` (start <= end).

### 6. Attempts, idempotency, replacement transaction

- Attempt state: `pending -> processing -> succeeded | failed` with error text
  (safe, bounded). Document state reflects currently searchable state:
  - First ingestion: `pending -> indexed` on success; `failed` on failure with
    zero usable chunks.
  - Reprocessing an already indexed document (internal/admin path; no new UI
    in this slice unless approved): old chunks stay searchable while new
    attempt runs; final replacement swaps chunks/entities in one transaction;
    failed replacement records attempt failed and leaves old indexed version
    intact.
- Final transaction (after all costly work): delete prior chunks/entities for
  document, insert replacement chunks/embeddings/entities/table rows, update
  `documents.status='indexed'`, `active_attempt_id`, clear error. Rollback on
  failure preserves prior indexed state.
- Redelivered/retried task replaces rather than appends because final write
  deletes prior rows first in the same transaction.
- Worker marks attempt failed in a separate safe transaction; document status
  updated only according to lifecycle rules above.

### 7. Deletion state machine

1. Authenticated DELETE marks `documents.status='deleting'` and deletes its
   chunks/entities immediately in one transaction; commit; returns 202;
   enqueue `purge_document(document_id)` after commit; stale `deleting` rows are
   re-enqueued by a periodic sweeper (Celery beat schedule) covering
   crash-between-commit-and-enqueue.
2. Purge worker deletes object from private storage (object not found = success),
   then deletes document row (cascade/metadata cleanup per retention rules);
   writes audit events (`document.delete_requested`, `document.deleted`).
3. Failures stay `deleting` with bounded `delete_error` + retry backoff; list
   exposes state; both partial-failure orderings are safely retryable.
4. Retrieval queries naturally exclude deleting documents once chunks are
   removed; future content endpoint returns 410 while deleting.

### 8. Observability

- Structured JSON logs: request ids, tenant id (when auth), document/attempt ids
  as safe references, timings, parser/chunk/warning counts, error categories;
  never document content, raw filenames as content, keys, headers, or query.
- Audit events for upload accepted/rejected/duplicate/document delete request/
  delete complete; worker failures recorded safely.
- Metrics: upload/delete request counts, document status counts, worker task
  success/failure/retry counters with bounded labels only; no tenant/document/
  key/request IDs as label values. API `/metrics` must include worker task
  metrics (implementation plan chooses bounded shared store/multiprocess
  approach; must not add high-cardinality labels).

---

## Testing Strategy and Acceptance Criteria

1. **Unit tests (no external services):**
   - PDF page text + page numbers; DOCX paragraph locators with null page;
     plain-text locators; image-only/scanned PDF detection; corrupt PDF error.
   - Page-boundary prose splitting; token budget/overlap using bge tokenizer;
     content vs embedding_text truncation warning; deterministic chunks.
   - Embedding wrapper produces 384-dim non-zero vectors (fake/injectable
     model in unit; real model in integration).
   - GLiNER fixed schema + deterministic normalization (dates, explicit money,
     ambiguous stays null) + offsets boundaries.
   - Attempt/document transition rules (first failure vs replacement failure
     preserving old version), idempotency/hash duplicate logic, deletion state
     transitions and retry safety.
   - Worker task payload has only document_id/attempt_id; task settings
     `acks_late`/`task_reject_on_worker_lost`/visibility/retry; tenant lookup
     failure refuses; deleting document refuses.
   - Error sanitization/no content/keys in logs.

2. **Integration tests (isolated pinned stack, extend `--test` selectors):**
   - `ingest-api`: authenticated upload text/PDF/DOCX via API, MinIO object
     private/created server-key, DB documents/attempts/audit rows, duplicate
     hash idempotency/race, unsupported/empty/cross-tenant 404/401 rejections,
     append-only audit events, tenant isolation on list/delete.
   - `ingest-worker`: process task against real PostgreSQL/Redis/MinIO (or
     in-process task service per approved harness design) with real parser and
     embeddings (model cache required; failure is not silently skipped):
     chunks with observed pages/locators, 384-dim embeddings, chunk_entities,
     status indexed/attempt succeeded, replacement preserves old on failure,
     scanned/corrupt fail with zero chunks, redelivery yields one chunk set.
   - `ingestion-gate`: Gate 5 prose subset fixtures (text PDF, DOCX, plain text,
     multi-column/table PDF text best-effort, image-only PDF, corrupt PDF),
     token/budget/truncation warnings, idempotency/reprocess/delete object +
     chunks, entity normalization, no cross-tenant leakage.
   - Delete state machine: DELETE hides chunks immediately, purge removes
     object+row, missing object/successful retry, failure keeps deleting with
     retry, audit events, list state.
   - Worker metrics visible in API `/metrics` with bounded labels; no forbidden
     IDs/content.
3. **Fixtures:** committed under `tests/fixtures/ingestion/` with ground truth
   (known page text, paragraph ranges, expected counts); no production data.
4. **Gates:** relevant Gate 5 (prose subset; table milestone adds table
   assertions later) and Gate 6 cross-tenant/worker isolation checks pass in
   isolated harness; `./scripts/check.sh` stays green.

---

## Boundaries

Always:
- Use parse-observed locators; never invent page numbers.
- Keep expensive processing outside DB transactions; final write is atomic and
  idempotent replacement.
- Pass tenant identity only from authenticated principal / security-definer
  resolution; transaction-local context; worker never trusts tenant in payload.
- Keep stored objects private and server-keyed; no presigned URLs; no raw
  document content in logs/evidence.
- Fail closed on scanned/corrupt/unsupported files with explicit error and zero
  usable chunks; do not skip integration gates when prerequisites unavailable.

Ask first:
- Adding/changing document/attempt schema columns or new migration functions.
- Changing chunk token budget/overlap/truncation rules or fixture expectations.
- Changing worker framework/model revisions/dependencies or storage client.
- Adding table extraction, content endpoint, reprocess API, or UI in this slice.

Never:
- Use `async def` Celery tasks or share async engine across worker event loops.
- Fabricate page numbers, silently drop content, or append chunks on retries.
- Log document content, query text by default, keys, auth headers, or cookies.
- Use superuser/BYPASSRLS for app/worker traffic; bypass tenant RLS.
- Mark gates green when Docker/models/fixtures are unavailable.

- Worker credentials and model cache paths come from settings; an unreachable
  storage endpoint or missing pinned model at startup fails loudly rather than
  skipping gates.

---

## Resolved Decisions (approved 2026-12-17)

1. **Model download/cache policy:** pin bge/GLiNER model identifiers and
   revisions in settings; cache under a configurable, content-keyed model
   directory (`MODEL_CACHE_DIR`, default `backend/.cache/models`). CI and the
   isolated integration harness download pinned models on first run into that
   cache and fail loudly with a nonzero exit if download or load fails; unit
   tests inject deterministic fake tokenizers/embedders/extractors.
2. **Worker metrics transport:** keep the single API `/metrics` Prometheus
   endpoint. Workers write bounded counters (task started/succeeded/failed/
   retried) to Redis under fixed keys with bounded label validation only, and
   the API merges those counters into the rendered `/metrics` output alongside
   the in-process `MetricsRegistry`. No tenant, document, key, or request IDs
   are ever written to metric keys or labels.
3. **Reprocessing trigger:** no public `POST /documents/{id}/reprocess`
   endpoint in this slice and no CLI wrapper required. Provide an internal
   service attempt-creator path used by tests and operations; a public API can
   be added in a later slice.
4. **Bucket provisioning:** an explicit `ensure_bucket()` storage helper is
   called at API startup (lifespan), worker startup, and the integration
   harness. The bucket is created private; unreachable storage or bucket setup
   failure fails loudly at startup.
