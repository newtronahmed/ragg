# Ingestion Slice — Task Breakdown

Status: Draft for human review (Phase 3: Tasks). No implementation begins until
approved.

Spec: `specs/02-ingestion-slice.md`
Plan: `specs/02-ingestion-plan.md`
Project spec: `specs/00-project-spec.md`
Authority: `rag-verification/DECISIONS.md`

Rules for every task:
- Only mark complete with command output as evidence.
- If implementation discovers a needed contract change, update the spec first.
- No task should touch more than ~5 files or be XL. Shared files are owned by
  the task listed; later tasks may modify them only at explicit integration
  points noted below.
- Commands use `uv --directory backend ...` from repo root unless noted.
- Unit tests never require Docker, network models, or real MinIO/Redis/DB;
  integration tests never silently skip when prerequisites are unavailable.
- No document content, raw filenames, keys, auth headers, or query text in
  logs, audit metadata, metrics, or evidence.

Task sizes: XS (1 file), S (1–2), M (3–5); an occasional small config/doc
side-file may push a task one file over when unavoidable. No XL tasks.

---

## Phase A — Dependencies, model spike, storage, fixtures

### Task 01: Ingestion dependencies and settings

**Description:** Add the runtime/test dependency set for ingestion and extend
typed settings and `.env.example` for storage, upload limits, chunking/model,
worker, deletion sweeper, and sync DB configuration.

**Acceptance criteria:**
- `backend/pyproject.toml` adds boto3, celery[redis], redis,
  python-multipart, PyMuPDF, python-docx, FastEmbed, and `psycopg[binary]`;
  `uv --directory backend sync --frozen` succeeds on Python 3.12. Final pinned
  GLiNER ONNX CPU packages are added in Task 02 after the spike verifies them
  (Task 01 does not block on the spike).
- `Settings` adds upload, chunking/embedding, model IDs/revisions,
  `MODEL_CACHE_DIR` (default `backend/.cache/models`), worker retry/visibility/
  concurrency (`WORKER_CONCURRENCY=2` documented starting point)/ONNX thread
  limits, delete sweeper threshold/limit/interval, `minio_secure`, and derived
  `sync_database_url` (psycopg, percent-encoded credentials).
- Settings validators reject overlap >= target, embedding max tokens > 512,
  non-positive limits, and preserve production `EVAL_LOG_QUERIES` guard.
- `.env.example` lists new variable names with safe placeholders/comments;
  `.gitignore` excludes `backend/.cache/`; no secrets committed.

**Verification:**
- `uv --directory backend sync --frozen`
- `uv --directory backend run pytest tests/unit/test_config.py -q`
- `./scripts/check.sh`

**Dependencies:** None

**Files likely touched:** `backend/pyproject.toml`, `backend/uv.lock`,
`backend/app/core/config.py`, `backend/tests/unit/test_config.py`,
`.env.example`, `.gitignore`

**Estimated scope:** M

---

### Task 02: Pinned model runtime and cache spike

**Description:** Fail-fast CPU spike proving the pinned bge-small-en-v1.5
tokenizer/embedder (384 dims, 512-token window) and GLiNER fixed-schema ONNX
inference load and run through the chosen packages, with cache reuse and loud
failure.

**Acceptance criteria:**
- A scripted spike runs candidate GLiNER ONNX CPU packages via a temporary
  `uv run --with ...` mechanism (no circular dependency on Task 01's committed
  dependencies), downloads/loads pinned bge and GLiNER artifacts into
  `MODEL_CACHE_DIR`, verifies bge tokenizer token counts and truncation to 512,
  produces a 384-dimension non-zero embedding for sample text, and runs GLiNER
  with fixed labels (`organizations`, `dates`, `monetary_values`,
  `reference_ids`) returning observed entities on sample text with no GPU.
- Second run with the populated cache works with networking disabled/offline
  (or proves no network access needed); a missing/invalid cache fails loudly.
- `evidence/ingestion-model-spike.md` records exact package versions, model
  IDs/revisions, artifact sizes/hashes, cache path, CPU timings, and observed
  behavior; if ONNX CPU is unsupported or a model differs, stop and update
  spec/DECISIONS before implementing wrappers. Verified GLiNER ONNX CPU
  packages are then pinned in `backend/pyproject.toml`/`uv.lock` as an explicit
  follow-up edit in this task; `uv sync --frozen` and `./scripts/check.sh`
  still pass.
- No sample/production document content in evidence; only safe synthetic text.

**Verification:**
- `uv --directory backend run python ../scripts/spike-ingestion-models.py` with
  the temporary candidate GLiNER ONNX packages supplied via `uv run --with ...`
  (exact package specs recorded in `evidence/ingestion-model-spike.md`)
- rerun and record output/evidence; pin GLiNER packages, then `uv --directory
  backend sync`/`sync --frozen`; `./scripts/check.sh`

**Dependencies:** Task 01

**Files likely touched:** `scripts/spike-ingestion-models.py`,
`evidence/ingestion-model-spike.md`, `backend/app/ingestion/model_config.py`
(optional shared model constants), `backend/pyproject.toml`, `backend/uv.lock`
(final pinned GLiNER packages)

**Estimated scope:** M

---

### Task 03: S3/MinIO storage adapter and bucket bootstrap

**Description:** Implement the sync boto3 storage adapter, async API wrapper,
private `ensure_bucket()` helper, and deterministic server-generated object key
helper for tenant documents.

**Acceptance criteria:**
- `ensure_bucket()` idempotently creates the configured private bucket, does
  not set public policy/ACL, and raises a typed loud error when storage is
  unreachable or bucket creation fails; a runnable module/entry point exists
  for the integration harness (`python -m app.storage.bootstrap`).
- Object key helper returns
  `tenants/<tenant_uuid>/documents/<document_uuid>/original` only; rejects or
  never uses raw filenames/presigned URLs.
- Sync adapter provides put bytes/file-obj, get bytes, delete (object not
  found returns success), exists/head as needed; errors are typed/sanitized and
  never log credentials or content.
- Async wrapper delegates via `asyncio.to_thread`; no async boto3/event-loop
  misuse.
- Unit tests use a fake boto3 client to verify private bucket creation,
  idempotency, key generation, not-found delete success, error mapping, and
  no presigned URL calls.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_storage_s3.py -q`
- `./scripts/check.sh`

**Dependencies:** Task 01

**Files likely touched:** `backend/app/storage/__init__.py`,
`backend/app/storage/s3.py`, `backend/app/storage/bootstrap.py`,
`backend/tests/unit/test_storage_s3.py`

**Estimated scope:** M

---

### Task 04: Committed synthetic ingestion fixtures and ground truth

**Description:** Create deterministic synthetic fixtures and ground-truth
metadata for prose ingestion tests: plain text, single/multi-page text PDF,
multi-column/table text PDF best-effort, DOCX with known paragraph ranges,
image-only PDF, and corrupt PDF.

**Acceptance criteria:**
- Generator script under `scripts/` creates committed fixtures under
  `tests/fixtures/ingestion/` and `ground_truth.json`; `--check` validates
  committed fixtures against expected markers/page/paragraph facts. The unit
  test resolves the fixtures directory programmatically from the repo root
  (not a fragile relative `../tests/...` guess from `backend/` cwd).
- Fixtures are synthetic, contain no real/production/copyrighted content, and
  cover known page text/page numbers, paragraph ranges, expected chunk
  boundaries/token-truncation trigger, image-only (no extractable text), and
  corrupt bytes.
- Ground truth records fixture names, media types, observed page numbers,
  locator expectations, key text markers, and expected failure category;
  content is test-only synthetic text.
- Unit test validates fixtures exist, are parseable/expected failures, and
  ground-truth markers match.

**Verification:**
- `uv --directory backend run python ../scripts/generate-ingestion-fixtures.py --check`
- `uv --directory backend run pytest tests/unit/test_ingestion_fixtures.py -q`

**Dependencies:** Task 01 (PyMuPDF/python-docx)

**Files likely touched:** `scripts/generate-ingestion-fixtures.py`,
`tests/fixtures/ingestion/*`, `tests/fixtures/ingestion/ground_truth.json`,
`backend/tests/unit/test_ingestion_fixtures.py`

**Estimated scope:** M

---

## Phase B — Pure processing pipeline

### Task 05: Parsers and observed locators

**Description:** Implement pure parsers for PDF (PyMuPDF per page), DOCX
(python-docx paragraphs), and plain text with observed locators and typed
failure categories.

**Acceptance criteria:**
- PDF parser returns per-page observed `page_number` (1-based) and text only
  for pages with text; no fabricated page numbers; non-whitespace text below
  `MIN_EXTRACTABLE_TEXT_CHARS` across document raises typed
  `NoExtractableTextError` ("no extractable text").
- DOCX parser returns paragraphs in order with `page_number=None` and locator
  `{"type":"paragraphs","start":n,"end":m}` (1-based observed paragraphs).
- Plain text parser returns sections/paragraphs in order with `page_number=None`
  and a structured paragraph locator; blank-only input fails as no text.
- Corrupt/unreadable PDF/DOCX raises typed `CorruptDocumentError`; unsupported
  media raises `UnsupportedFileTypeError`; no external side effects/DB access.
- Unit tests cover all fixtures: observed page text/numbers, DOCX/plain
  locators with null page, image-only detection, corrupt PDF, unsupported
  type, and threshold boundary.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_parsers.py -q`
- `./scripts/check.sh`

**Dependencies:** Task 04

**Files likely touched:** `backend/app/ingestion/__init__.py`,
`backend/app/ingestion/parsers.py`, `backend/tests/unit/test_parsers.py`

**Estimated scope:** M

---

### Task 06: Token-aware prose chunking and embedding-text truncation

**Description:** Implement page-boundary prose chunking measured by an
injected bge-tokenizer protocol, deterministic chunk IDs/order, `content` vs
512-token `embedding_text`, and truncation warning metadata.

**Acceptance criteria:**
- Chunking never spans two PDF pages; each chunk has page_number/locator for
  its observed segment, ordered deterministically, and deterministic IDs
  derived from document/attempt/page/locator/index.
- Target budget ~400 tokens and ~15% overlap measured through the injected
  tokenizer; sentence/paragraph boundaries preferred; oversized units split
  safely without exceeding configured ceiling; empty pages skipped.
- `content` preserves full parser-observed chunk text; `embedding_text` is
  truncated at `EMBEDDING_MAX_TOKENS` (512) using the tokenizer protocol when
  content exceeds it, and the chunk carries a truncation warning flag/count.
- Unit tests with a deterministic fake tokenizer prove budget/overlap,
  page-boundary split, deterministic IDs/order, oversized split, truncation
  flag, and empty pages; no DB/model/network.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_chunking.py -q`
- `./scripts/check.sh`

**Dependencies:** Task 04 (fixtures for integration in 05/09; can run with
synthetic strings)

**Files likely touched:** `backend/app/ingestion/chunking.py`,
`backend/tests/unit/test_chunking.py`

**Estimated scope:** M

---

### Task 07: bge-small-en-v1.5 embedding wrapper and tokenizer adapter

**Description:** Implement the FastEmbed/ONNX bge-small-en-v1.5 embedding
wrapper, pinned cache path/model revision handling, injectable fake, and real
bge tokenizer adapter implementing the chunking tokenizer protocol.

**Acceptance criteria:**
- Wrapper loads the pinned model from `MODEL_CACHE_DIR` per Task 02 spike,
  lazily/thread-safely, with bounded configurable batch/ONNX concurrency and
  no GPU dependency; failure to load/download raises a loud typed error.
- `embed_texts`/`embed_text` returns 384-dimension finite non-zero vectors and
  rejects empty input/output dimension mismatch; truncates or relies on
  embedding_text already bounded and never silently changes dimensions.
- Tokenizer adapter exposes token counting and truncation to a max token
  window for Task 06; real adapter uses the pinned bge tokenizer.
- Unit tests inject a deterministic fake embedder/tokenizer and verify shape/
  non-zero validation, batching, error handling, and cache path config; real
  model load is verified in integration tasks (21A/23A), not unit.
- No document content or model input text in logs/errors.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_embedding.py -q`
- `./scripts/check.sh`

**Dependencies:** Task 02, Task 06 (protocol), Task 01

**Files likely touched:** `backend/app/ingestion/embedding.py`,
`backend/tests/unit/test_embedding.py`

**Estimated scope:** M

---

### Task 08: GLiNER entity extraction and deterministic normalization

**Description:** Implement GLiNER ONNX CPU fixed-schema extraction wrapper and
deterministic normalization for dates and explicit-currency money, preserving
raw text and character offsets.

**Acceptance criteria:**
- Fixed schema/labels only: `organizations`, `dates`, `monetary_values`,
  `reference_ids`; no BERT/other extractor path; wrapper uses pinned model from
  `MODEL_CACHE_DIR`, injectable fake for unit tests, and loud load errors.
- Every entity preserves `raw_text` and character offsets into chunk `content`
  with `0 <= start_offset <= end_offset <= len(content)`; out-of-range model
  spans are clamped/rejected deterministically and never produce invalid rows;
  duplicates handled deterministically if needed.
- Deterministic normalization only: unambiguous dates normalize to ISO
  (`{"date":"YYYY-MM-DD"}`); money normalizes to `{"amount": <number>,
  "currency":"<ISO code>"}` only when currency is explicit, otherwise null;
  organizations/reference_ids normalized null unless unambiguous; raw_text
  always preserved.
- Unit tests with injected fake extractor cover fixed schema passing, offsets/
  boundaries, date variants/ambiguity, money with/without currency, non-ASCII
  offsets, and empty results; no DB/model download.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_entities.py -q`
- `./scripts/check.sh`

**Dependencies:** Task 02, Task 01

**Files likely touched:** `backend/app/ingestion/entities.py`,
`backend/tests/unit/test_entities.py`

**Estimated scope:** M

---

### Task 09: Pure in-memory ingestion pipeline orchestrator

**Description:** Compose parsers, chunking, embedding, and entity extraction
into a pure in-memory pipeline returning immutable chunks/entities/warnings or
typed processing errors, with no DB/storage/event-loop work.

**Acceptance criteria:**
- Pipeline input is bytes/media type/document_id/attempt_id/name + injected
  tokenizer/embedder/extractor; output has ordered chunks with content/
  embedding_text/384-dim embedding/page_number/locator/entities JSONB,
  flattened entity rows with normalized values/offsets, warning counts
  (including truncation), and statistics.
- Uses observed parser locators; page-boundary semantics preserved; no chunk
  spans pages; scanned/corrupt/unsupported surfaces typed permanent errors
  with zero chunks; empty chunk output is treated as failure not indexed.
- No SQLAlchemy import/session/transaction/storage/network in pipeline module;
  deterministic output for identical inputs; no raw content in exceptions.
- Unit tests cover fixtures with fake embedder/extractor: text/PDF/DOCX
  chunks, page/paragraph locators, truncation warnings, entity flattening,
  scanned/corrupt failure, deterministic rerun.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_pipeline.py -q`
- `./scripts/check.sh`

**Dependencies:** Tasks 05–08

**Files likely touched:** `backend/app/ingestion/pipeline.py`,
`backend/tests/unit/test_pipeline.py`

**Estimated scope:** M

---

## Phase C — Persistence boundary, lifecycle, workers

### Task 10: Worker tenant-resolution migration and helpers

**Description:** Add migration `0003_ingestion_functions` with narrow
SECURITY DEFINER worker helpers for tenant resolution, purge resolution, and
stale-deleting sweeps, plus owner grants/RLS policies and execute grants only
to `rag_app`; add integration role/behavior test and `ingest-db` selector.

**Acceptance criteria:**
- Migration creates `resolve_document_tenant_for_processing(document_id,
  attempt_id)`, `resolve_document_tenant_for_purge(document_id)`, and
  `list_stale_deleting_documents(stale_after_seconds, max_rows)` owned by
  `rag_provision_owner`, `SECURITY DEFINER`, fixed `search_path`, returning
  only tenant UUID/null or bounded opaque document IDs (sweep); no content.
- Processing helper returns tenant only for existing non-deleting document with
  matching attempt; purge helper returns tenant only for existing deleting
  document; sweep returns bounded deleting IDs older than threshold.
- `rag_provision_owner` has only narrow owner SELECT grants and SELECT-only
  RLS policies needed by these functions (owner policies are not function-
  scoped by PostgreSQL; keep them SELECT-only on the non-login owner role
  mirroring the 0002 precedent); execute revoked from PUBLIC and other roles,
  granted only to `rag_app`; no superuser/BYPASSRLS path; migration runs as
  `rag_migrator` and downgrade removes functions/policies/grants cleanly.
- Integration test against pinned DB verifies ownership/security-definer/
  grants, RLS behavior for valid/missing/mismatch/deleting/stale cases, that
  `rag_app` gains no additional cross-tenant read capability from the owner
  policies, and that helper cannot return other data; existing foundation
  tests stay green.
- `scripts/integration-tests.sh` adds `--test ingest-db` selector mapping to
  `tests/integration/test_worker_resolution.py` preserving other selectors.

**Verification:**
- `./scripts/integration-tests.sh --slice foundation --test ingest-db`
- `./scripts/integration-tests.sh --slice foundation --test roles`
- `./scripts/check.sh`

**Dependencies:** Task 09 not required; foundation schema/migrations merged

**Files likely touched:**
`backend/migrations/versions/0003_ingestion_functions.py`,
`backend/tests/integration/test_worker_resolution.py`,
`scripts/integration-tests.sh`

**Estimated scope:** M

---

### Task 11: Sync DB boundary and pure lifecycle transition rules

**Description:** Add sync SQLAlchemy/psycopg engine/session factory with
transaction-local tenant context for workers, and pure attempt/document
transition rules shared by worker/API services.

**Acceptance criteria:**
- `sync_database_url` (psycopg, percent-encoded) drives a sync engine/session
  factory/context manager that sets `app.tenant_id` with transaction-local
  `set_config(..., true)` inside the same transaction and clears on
  commit/rollback; no session-level GUC, no async engine/event loop.
- Pure transition rules define valid attempt statuses/transitions
  (`pending -> processing -> succeeded|failed`), document status decisions:
  first ingestion pending->processing->indexed/failed; replacement indexed
  remains indexed during processing; replacement failure keeps indexed; delete
  transitions `deleting`; illegal transitions raise typed errors.
- Unit tests cover URL encoding/settings, transaction-local SQL call semantics
  with fakes, and every transition branch (first failure, replacement success/
  failure preserving indexed, redelivery/idempotent decisions, deleting). A
  real-DB sync pool-reuse test (set tenant, commit/rollback, reused connection
  has empty `current_setting('app.tenant_id', true)`) is required in Task 21A.
- No inference/storage/network in sync DB module; errors safe.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_sync_db.py tests/unit/test_transitions.py -q`
- `./scripts/check.sh`

**Dependencies:** Task 01, Task 10 (for later integration)

**Files likely touched:** `backend/app/core/sync_db.py`,
`backend/app/ingestion/transitions.py`,
`backend/tests/unit/test_sync_db.py`,
`backend/tests/unit/test_transitions.py`

**Estimated scope:** M

---

### Task 12: Sync worker lifecycle service (replacement, purge, failure, reprocess)

**Description:** Implement sync lifecycle persistence operations used by
workers and the internal reprocess path: start processing, transactional
replacement, failure recording, delete finalization/error, and internal
reprocess attempt creation.

**Acceptance criteria:**
- Functions take a tenant-scoped sync session and IDs; start processing re-reads
  document/attempt under RLS and refuses missing/deleting/mismatch; replacement
  transaction **re-reads the document row in the same transaction and refuses/
  rolls back if status is `deleting` or attempt ownership changed** (closing
  the DELETE-vs-replacement race), then deletes prior chunks/entities for the
  document, inserts new chunks/entities, updates document
  `indexed`/active_attempt/error to clear, attempt `succeeded`, and writes
  `document.indexed` audit with safe metadata in one transaction; rollback
  leaves prior indexed state intact.
- Failure operation marks attempt failed with bounded safe error and updates
  document to `failed` only when no prior indexed version exists; preserves
  `indexed` during replacement failure; redundant/redelivered successful
  attempt replacement is idempotent (one chunk set).
- Delete mark removes chunks/entities for the document in one transaction and
  sets `deleting` **and bumps `updated_at` to `CURRENT_TIMESTAMP`** (required by
  the Task 10 stale-deleting sweeper threshold). purge finalization deletes document row (cascade) and writes
  `document.deleted`; delete-error recording sets safe bounded `delete_error`
  while keeping `deleting`; document row absent treated as already purged.
- Internal `create_reprocess_attempt` service function creates a new pending
  attempt for an existing non-deleting document without altering current
  indexed chunks/status; no public API or CLI wrapper is added in this slice.
- Unit tests with fake session/row objects verify transaction boundaries,
  prior-chunk deletion before insert, deleting-status refusal in the final
  replacement transaction, rollback preservation, failure/indexed rules,
  delete/purge order, audit calls, and bounded errors.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_lifecycle_service.py -q`
- `./scripts/check.sh`

**Dependencies:** Task 11, Task 18 contracts (audit helper may land later;
import at integration point)

**Files likely touched:** `backend/app/ingestion/lifecycle.py`,
`backend/tests/unit/test_lifecycle_service.py`

**Estimated scope:** M

---

### Task 13: Celery app configuration and ID-only task envelope

**Description:** Configure the synchronous Celery app for Redis broker with
reliability settings and typed task payload validation carrying only IDs.

**Acceptance criteria:**
- Celery app is sync (`def` tasks only, no async tasks/engines), broker URL
  derived from Redis settings with auth, `acks_late=True`,
  `task_reject_on_worker_lost=True`, explicit visibility timeout,
  `worker_prefetch_multiplier=1`, `worker_concurrency=2` documented starting
  point (tunable later by measurement; per-task `WORKER_ONNX_THREADS=1`),
  JSON serializer, timezone UTC, bounded `max_retries`/backoff settings from
  Task 01, and import/include config for both `app.workers.tasks` and
  `app.workers.maintenance` modules.
- Celery `beat_schedule` includes periodic `sweep_deleting_documents` every
  `DELETE_SWEEP_INTERVAL_SECONDS` (bounded), so stale deleting rows are
  re-enqueued without relying on manual invocation; runbook documents running
  worker + beat and the manual ops trigger.
- Payload dataclasses/validators accept only `{document_id, attempt_id}` for
  process task and `{document_id}` for purge task (UUID validated); unknown
  fields or tenant fields are rejected; no tenant id or content in payload.
- Enqueue helper serializes only validated ID payload; unit tests inspect app
  configuration/task options and payload rejection/acceptance without broker
  connection.
- Errors/logs safe, no broker credentials logged.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_worker_config.py -q`
- `./scripts/check.sh`

**Dependencies:** Task 01, Task 11

**Files likely touched:** `backend/app/workers/__init__.py`,
`backend/app/workers/celery_app.py`,
`backend/tests/unit/test_worker_config.py`

**Estimated scope:** M

---

### Task 14A: Process worker task and worker startup bucket ensure

**Description:** Implement the synchronous `process_document` Celery task and
worker startup path with injected services, tenant resolution, failure/retry
policy, transactional replacement (including deleting-status re-check), audit/
metrics, and `ensure_bucket()`.

**Acceptance criteria:**
- Task function is synchronous `def`; payload only document_id/attempt_id;
  resolves tenant via Task 10 helper in a short transaction, sets
  transaction-local tenant, re-reads document/attempt under RLS, refuses/acks
  missing/deleting/mismatch cases without trusting payload; never marks
  deleting docs active.
- Expensive work (MinIO get, parse, chunk, embed, GLiNER) executes outside DB
  transactions; final replacement uses Task 12 transaction which re-checks
  document not `deleting`/attempt ownership in the final transaction and
  refuses/rolls back if DELETE raced; redelivery replaces not appends; failure
  classification permanent vs transient: permanent corrupt/scanned/unsupported
  marks attempt failed immediately and document failed only if first
  ingestion; transient retries with bounded backoff and marks failed after
  exhaustion; prior indexed version preserved.
- Worker startup path calls `ensure_bucket()` (loud failure); metrics increments
  go through bounded Redis store (Task 15 interface) with safe labels; logs/
  audit metadata contain only safe IDs/counts/error categories.
- Unit tests with injected fake session/storage/pipeline/metrics verify
  ordering (no pipeline/storage calls inside open transaction), refusal paths,
  retries/exhaustion, permanent failure, replacement/failure semantics,
  deleting-race refusal, startup bucket failure, and safe audit.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_worker_tasks.py -q`
- `./scripts/check.sh`

**Dependencies:** Tasks 09–13, Task 03, Task 15 interface, Task 18 helpers
(may land later; import at integration point)

**Files likely touched:** `backend/app/workers/tasks.py`,
`backend/app/workers/bootstrap.py` (or startup hook in `celery_app.py`),
`backend/tests/unit/test_worker_tasks.py`

**Estimated scope:** M

---

### Task 14B: Purge and sweeper worker tasks

**Description:** Implement the synchronous `purge_document` and
`sweep_deleting_documents` Celery tasks with injected services, storage cleanup,
delete-error retries, bounded sweep re-enqueue, audit/metrics, and safe
refusal/ack behavior.

**Acceptance criteria:**
- Tasks are synchronous `def`; purge payload only document_id; resolves tenant
  via Task 10 purge helper, refuses/acks absent doc as already purged; deletes
  object (not found = success) outside DB transaction, then finalizes row
  deletion/audit via Task 12; failure records safe bounded `delete_error` in
  separate transaction while keeping `deleting`, with bounded retry/backoff;
  both partial-failure orderings retry safely exactly once on success.
- Sweep task calls `list_stale_deleting_documents` (bounded limit) and
  enqueues purge IDs only; beat-scheduled via Task 13 config; fresh rows not
  swept; no content/tenant IDs in payload/logs/audit.
- Metrics increments go through bounded Redis store with safe labels; audit
  metadata only safe IDs/counts/error categories.
- Unit tests with injected fake session/storage/metrics verify purge ordering
  (no DB transaction open during object delete), missing-object success,
  both partial failure/retry orderings, absent-doc ack, delete_error safe
  bound, sweep bounds/id-only enqueue, and safe audit.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_worker_maintenance_tasks.py -q`
- `./scripts/check.sh`

**Dependencies:** Tasks 03, 10–13, 15, Task 18 helpers (may land later;
import at integration point)

**Files likely touched:** `backend/app/workers/maintenance.py`,
`backend/tests/unit/test_worker_maintenance_tasks.py`

**Estimated scope:** M

---

### Task 15: Redis worker metrics store and API `/metrics` merge

**Description:** Extend bounded label registry for ingestion and implement
validated Redis worker counters merged into the existing API `/metrics`
Prometheus endpoint.

**Acceptance criteria:**
- Allowed labels/values extend with bounded `task` (`process_document`,
  `purge_document`, `sweep_deleting_documents`) and `status` (`pending`,
  `processing`, `indexed`, `failed`, `deleting`); any unknown label/value
  (tenant_id, document_id, key, request_id, content) is rejected before write.
- Worker counter store writes/reads Redis hash `ragg:metrics:worker` with
  validated fields; API reader uses short timeout, parses only known validated
  fields, merges sums with in-process registry for same metric/labels, renders
  Prometheus text; Redis failure logs safe warning and falls back to in-process
  metrics without exposing errors/secrets.
- Metric names include `worker_tasks_total{task,outcome}`,
  `document_status_transitions_total{status}`, upload/delete request counters;
  outcomes reuse/extend bounded enum only.
- Unit tests use fake Redis and existing registry to verify validation reject,
  merge/sum rendering, malformed key ignore, timeout/error fallback, and no
  forbidden label text; existing `/metrics` tests still pass.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_worker_metrics.py tests/unit/test_metrics_labels.py -q`
- `./scripts/check.sh`

**Dependencies:** Task 01, existing metrics module; interface used by Tasks
14A/14B

**Files likely touched:** `backend/app/observability/metrics.py`,
`backend/app/observability/worker_metrics.py`, `backend/app/api/metrics.py`,
`backend/tests/unit/test_worker_metrics.py`,
`backend/tests/unit/test_metrics_labels.py`

**Estimated scope:** M

---

## Phase D — Document API, startup wiring, observability

### Task 16: Async document service and upload/list/delete API

**Description:** Implement the authenticated `/documents` API with bounded
validation, SHA-256 idempotency/race cleanup, private storage upload, async
tenant-scoped DB transactions, post-commit enqueue, list contract, and 202
deletion request.

**Acceptance criteria:**
- Router endpoints require `get_current_principal`; tenant_id only from
  principal and transaction-local; responses/errors structured and safe; no
  cross-tenant existence leaks (404 for unknown/other tenant).
- `POST /documents` validates `.pdf`/`.docx`/`.txt` type + content type, empty
  -> 422, > `MAX_UPLOAD_BYTES` -> 413, unsupported -> 415; reads in bounded
  chunks into a spooled temp file while computing SHA-256; unsupported/empty
  writes safe `document.rejected` audit (tenant context where authenticated).
- New upload generates document id/key, stores private object, then in one
  async transaction inserts document `pending` + attempt `pending` + audit
  `document.uploaded`, commits, then enqueues only `{document_id, attempt_id}`
  via injected dispatcher; response 201 with duplicate false. Existing
  `(tenant_id, content_sha256)` returns 200 duplicate true without storage/
  enqueue and writes safe `document.duplicate` audit; unique-race loser cleans
  up orphan object and returns existing.
- `GET /documents` returns only principal tenant rows via RLS with id/name/
  status/error/delete_error/timestamps/active_attempt_id; no content/keys.
- `DELETE /documents/{id}`: unknown/other tenant 404; already deleting 202
  idempotent; otherwise transaction sets `deleting` (and updates `updated_at`
  to `CURRENT_TIMESTAMP` for the stale-deleting sweeper), deletes chunks/entities
  for document, writes `document.delete_requested`, commits, enqueues purge
  `{document_id}`, returns 202 `{document_id, status:"deleting"}`.
- Upload/delete handlers increment bounded metrics through the registry:
  `document_upload_requests_total{outcome}` (success/invalid/unauthorized/error
  or bounded outcomes), `document_delete_requests_total{outcome}`, and
  `document_status_transitions_total{status}` for document status transitions
  (pending/deleting), with no tenant/document/key/request IDs or content.
- Unit tests with fake session/storage/dispatcher cover all routes/status
  codes, validation bounds, hash duplicate/race cleanup, transaction/enqueue
  timing, audit calls, response shapes, auth/tenant derivation, bounded metric
  increments, and no content/key logging.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_documents_api.py -q`
- `./scripts/check.sh`

**Dependencies:** Tasks 03, 11, 13, 15, 18 helpers (integration point)

**Files likely touched:** `backend/app/api/documents.py`,
`backend/app/services/documents.py`,
`backend/tests/unit/test_documents_api.py`

**Estimated scope:** M

---

### Task 17: API startup wiring, dependency injection, and bucket ensure

**Description:** Wire document router and injected storage/dispatcher/metrics
reader into the FastAPI app lifespan, including loud `ensure_bucket()` at
startup and state objects for testability.

**Acceptance criteria:**
- `create_app` includes documents router; lifespan calls storage
  `ensure_bucket()` before serving and raises loudly on storage/bucket failure
  (unit test with failing fake); app.state exposes settings, engine/session
  maker, metrics registry, storage adapter, document service dispatch, Redis
  metrics reader, and dispatcher; resources disposed on shutdown.
- Existing foundation endpoints `/me`, `/health`, `/metrics` and startup
  behavior remain green; no route requires MinIO/Redis during import-only unit
  tests (startup side effects only in lifespan).
- Unit tests verify lifespan ensures bucket once, failure propagates, app
  state wiring is used by route handlers, and shutdown cleanup; optional
  create_app factory injection for fakes.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_app_startup.py tests/unit/test_me_contract.py tests/unit/test_health_metrics.py -q`
- `./scripts/check.sh`

**Dependencies:** Tasks 03, 15, 16

**Files likely touched:** `backend/app/main.py`,
`backend/app/services/documents.py` (integration point),
`backend/tests/unit/test_app_startup.py`

**Estimated scope:** M

---

### Task 18: Ingestion audit, log events, and safe error sanitization

**Description:** Add shared ingestion audit/logging helpers and bounded error
sanitization used by API and worker events, with redaction tests preventing
content/filenames/keys leak into logs, audit metadata, and metrics.

**Acceptance criteria:**
- Audit helper supports actions `document.uploaded`, `document.rejected`,
  `document.duplicate`, `document.delete_requested`, `document.deleted`,
  `document.processing_failed`, `document.indexed`, with actor_key_id optional
  (API key id or null), target type/id safe, metadata restricted to safe IDs/
  counts/categories/error codes; rejects or strips content, raw filenames,
  keys, headers.
- Safe error sanitization maps parser/storage/DB exceptions to bounded safe
  codes/messages (max configured length) without raw exception text/content/
  credentials; used for document/attempt `error`/`delete_error` and audit
  metadata.
- Safe structured log helpers emit request/tenant/document/attempt IDs,
  timings, counts, warning counts, error category only; never content,
  excerpts, raw filenames, API keys, authorization headers, cookies, query
  text; existing SafeJsonFormatter still applies.
- Unit tests verify audit metadata allowlist/sanitization, bounded error
  truncation, log redaction for ingestion events (including fake content/
  Authorization/key/filename fields), and no forbidden text.

**Verification:**
- `uv --directory backend run pytest tests/unit/test_ingestion_observability.py tests/unit/test_logging_redaction.py -q`
- `./scripts/check.sh`

**Dependencies:** Task 01; existing observability/audit foundation

**Files likely touched:** `backend/app/observability/audit.py` (or helper
module), `backend/app/observability/ingestion.py`,
`backend/tests/unit/test_ingestion_observability.py`,
`backend/tests/unit/test_logging_redaction.py`

**Estimated scope:** M

---

## Phase E — Isolated integration harness, gate tests, docs/evidence

### Task 19: Extend isolated integration harness and shared fixtures

**Description:** Extend `scripts/integration-tests.sh` and integration
conftest for ingestion selectors, model cache directory, bucket ensure step,
and shared client/storage/tenant helpers used by ingestion integration tests.

**Acceptance criteria:**
- Script adds selectors `ingest-api`, `ingest-worker` (matches worker
  process happy path and failure test modules), `ingest-deletion`,
  `ingestion-gate` (matches prose gate and isolation modules), and
  `ingest-metrics`, while keeping `ingest-db` and all foundation selectors/
  default full suite intact. Selector resolution must tolerate files not yet
  created at the selector's first consuming task: implement selectors as `-k`
  filters over `tests/integration` (module-stem keyword matching, e.g.
  `ingest_worker` matches the worker test modules when present and simply
  matches nothing for a not-yet-existing future module) or runtime-filter to
  existing files, so Task 21A/23A verification commands pass before their A/B
  split siblings land.
- Isolated env exports `MODEL_CACHE_DIR` (default repo
  `backend/.cache/models`), existing MinIO/Redis/DB values, and after stack
  healthy/bootstrap/alembic runs storage bootstrap (`ensure_bucket()`) before
  pytest; failures exit non-zero loudly; no skips when prerequisites missing.
- `conftest.py` adds shared fixtures/helpers for authenticated principals/
  headers, app/client lifecycle, sync worker settings/session, storage client,
  model cache path awareness, and cleanup of documents/objects/Redis metrics
  created by tests; fixtures remain isolated per test/session and don't leak
  tenants.
- Unit/script verification: shell syntax check, help/selectors listing, and
  foundation smoke selector still runs identically.

**Verification:**
- `bash -n scripts/integration-tests.sh`
- `./scripts/integration-tests.sh --slice foundation --test smoke`
- `./scripts/check.sh`

**Dependencies:** Tasks 03, 10, 11, 17

**Files likely touched:** `scripts/integration-tests.sh`,
`backend/tests/integration/conftest.py`

**Estimated scope:** M

---

### Task 20: Integration — document upload/list/delete API contract

**Description:** Add real-stack integration tests for authenticated document
API upload, list, delete request, idempotency/race, storage privacy, DB rows,
audit events, and isolation using the isolated pinned stack.

**Acceptance criteria:**
- Against real PostgreSQL/Redis/MinIO (app in-process; storage ensured):
  authenticated POST `/documents` accepts text/PDF/DOCX, returns 201, creates
  private object at server-generated key (anonymous GET denied; key contains
  IDs not raw filename), inserts document/attempt/audit rows, enqueues/captures
  payload with only `{document_id, attempt_id}`.
- Duplicate identical bytes returns 200 existing without new object/attempt/
  enqueue; concurrent duplicate uploads produce one document and no orphan
  object (loser cleanup verified); rejected empty/unsupported/oversized/401
  cases produce structured errors and safe audit where authenticated;
  unsupported types rejected before storage/DB.
- GET `/documents` lists only tenant rows with contract fields; cross-tenant
  list/delete yields 404/no existence leak; audit events append-only and
  tenant-scoped; DELETE unknown/other tenant 404, own document marks deleting,
  removes chunks/entities immediately, writes delete_requested audit, returns
  202, enqueues `{document_id}` only; repeated delete idempotent 202.
- Test assertions include response safety (no content/key/stack in body/logs/
  audit metadata) and cleanup of test documents/objects.

**Verification:**
- `./scripts/integration-tests.sh --slice foundation --test ingest-api`

**Dependencies:** Tasks 16–19, Task 18, Task 12 fixtures/DB

**Files likely touched:** `backend/tests/integration/test_ingest_api.py`

**Estimated scope:** M

---

### Task 21A: Integration — worker process happy path and sync pool reuse

**Description:** Add real-stack synchronous worker process integration tests for
text/PDF/DOCX parsing, observed locators, real bge embeddings, real GLiNER
entities, transactional indexed lifecycle, redelivery/reprocess success,
non-transactional expensive work, and sync pool-reuse isolation.

**Acceptance criteria:**
- Executes sync worker task/service against real PostgreSQL/Redis/MinIO and
  real pinned models from `MODEL_CACHE_DIR` (missing/failed model load fails
  test loudly): produces chunks with observed PDF pages / DOCX paragraph
  locators / plain locators, `content`/`embedding_text`, 384-dim non-zero
  embeddings, `chunk_entities` rows with raw text/normalized/offsets, document
  status indexed, attempt succeeded, `document.indexed` audit.
- Redelivery/rerun of same attempt replaces chunks (one chunk set, no
  duplicates); internal reprocess attempt success swaps chunks/entities and
  active attempt atomically; document stays searchable with old chunks during
  processing.
- Storage/parse/embed calls observed outside any open DB transaction (session
  transaction spy/injected wrapper proves no transaction held during expensive
  work); sync engine real-DB pool-reuse test proves after tenant transaction
  commit/rollback a reused pooled connection has empty
  `current_setting('app.tenant_id', true)`.
- No content/keys in logs/audit metadata/evidence; cleanup after tests.

**Verification:**
- `./scripts/integration-tests.sh --slice foundation --test ingest-worker`

**Dependencies:** Tasks 09–13, 14A, 14B, 15, 19, 20 fixture helpers

**Files likely touched:** `backend/tests/integration/test_ingest_worker.py`

**Estimated scope:** M

---

### Task 21B: Integration — worker failures, replacement preservation, refusals

**Description:** Add real-stack worker process integration tests for permanent
failures, transient retry/failure marking, replacement failure preserving prior
indexed version, tenant-resolution refusal paths, DELETE-vs-replacement race,
and cross-tenant isolation.

**Acceptance criteria:**
- Scanned/image-only PDF and corrupt PDF fail with safe bounded error, zero
  chunks/entities, document failed (first ingestion); unsupported/empty cases
  remain failed with zero usable chunks; no chunks appended on failure.
- Replacement failure (injected pipeline/transient error after retry
  exhaustion) marks new attempt failed while old indexed chunks/status/embedding
  remain intact and searchable; DELETE committing before final replacement
  causes final transaction to refuse/roll back (no chunks resurrected for
  deleting document).
- Transient storage/worker error behavior verified via retry configuration/
  failure marking without flaky sleeps; bounded safe error text; worker
  refusals for missing/deleting/attempt-mismatch/wrong-document resolve before
  processing; cross-tenant chunks/entities not visible.
- No content/keys in logs/audit metadata/evidence; cleanup after tests.

**Verification:**
- `./scripts/integration-tests.sh --slice foundation --test ingest-worker`

**Dependencies:** Tasks 14A, 15, 18–20, 21A

**Files likely touched:**
`backend/tests/integration/test_ingest_worker_failures.py`

**Estimated scope:** M

---

### Task 22: Integration — deletion state machine, purge, retries, sweeper

**Description:** Add real-stack integration tests for DELETE mark/hide-chunks,
purge object+row removal, missing object success, partial failure retry, stale
deleting sweeper re-enqueue, audit events, and list state.

**Acceptance criteria:**
- DELETE removes chunks/entities immediately and hides document retrieval
  data before purge; purge task deletes MinIO object then document row (cascade
  attempts) and writes `document.deleted`; deleting document absent from
  searchable chunks; list exposes `deleting` then row gone/404 after purge.
- Missing object during purge succeeds; injected object-delete failure and
  row-delete failure each keep status `deleting` with bounded safe
  `delete_error`, audit stays safe, retry after clearing fault completes both
  partial orderings exactly once (idempotent retry).
- Stale deleting document older than `DELETE_SWEEP_AFTER_SECONDS` is returned
  by helper/sweeper and purge re-enqueued bounded by limit; fresh deleting row
  not swept; sweep payload only document IDs.
- Audit contains delete_requested + deleted events with safe metadata (no
  content/keys/filenames); tenant isolation verified (other tenant doc/chunks
  unaffected); cleanup.

**Verification:**
- `./scripts/integration-tests.sh --slice foundation --test ingest-deletion`

**Dependencies:** Tasks 10, 12, 14A, 14B, 19, 21A, 21B

**Files likely touched:** `backend/tests/integration/test_ingest_deletion.py`

**Estimated scope:** M

---

### Task 23A: Integration — Gate 5 prose fixture matrix

**Description:** Add fixture-driven Gate 5 prose integration tests covering
text PDF, DOCX, plain text, best-effort table/multi-column PDF, image-only and
corrupt PDF, locators, token budget/overlap, truncation warnings, and entity
normalization.

**Acceptance criteria:**
- Gate 5 prose fixtures pass end-to-end: text PDF (single/multi-page) observed
  page numbers, DOCX paragraph locators with null page, plain text locator,
  multi-column/table PDF text best-effort accepted without fabricated pages,
  image-only PDF fails zero chunks, corrupt PDF fails zero chunks, ground-truth
  text/page/locator markers observed.
- No chunk spans two PDF pages; token budget/overlap verified against real bge
  tokenizer; long fixture triggers embedding_text truncation warning while
  full `content` preserved; deterministic chunk counts/ordering for rerun.
- Entity extraction produces expected fixed types/raw texts/normalized dates/
  explicit money/null ambiguity/offsets from fixtures; `chunk_entities` matches
  chunk JSONB; no content/keys in logs/evidence; cleanup after tests.

**Verification:**
- `./scripts/integration-tests.sh --slice foundation --test ingestion-gate`

**Dependencies:** Tasks 04–09, 19–21A

**Files likely touched:** `backend/tests/integration/test_ingestion_gate.py`

**Estimated scope:** M

---

### Task 23B: Integration — Gate 5 lifecycle and Gate 6 isolation

**Description:** Add integration tests for Gate 5 idempotency/reprocess/delete
and Gate 6 cross-tenant/worker/audit/metrics isolation across ingestion.

**Acceptance criteria:**
- Idempotent duplicate upload does not duplicate work/chunks; reprocess
  replacement success swaps version and failure preserves old indexed version;
  delete removes object+chunks/entities+row and is retryable; audit events
  recorded for these transitions safely.
- Gate 6 isolation: tenant A cannot list/delete/see tenant B documents;
  chunks/entities/vectors for A not visible to B even with shared document
  names/hashes; worker refuses cross-tenant/mismatched attempts/deleting docs;
  audit events scoped/append-only; no forbidden IDs/content in logs/metrics;
  no cross-tenant leakage in error/404 responses.
- No content/keys in logs/audit metadata/evidence; cleanup after tests.

**Verification:**
- `./scripts/integration-tests.sh --slice foundation --test ingestion-gate`

**Dependencies:** Tasks 20, 21B, 22, 23A

**Files likely touched:** `backend/tests/integration/test_ingestion_isolation.py`

**Estimated scope:** M

---

### Task 24: Integration — worker metrics in API `/metrics`

**Description:** Verify worker task/status metrics written to Redis by real
worker execution appear in API `/metrics` with bounded labels and no forbidden
values/content.

**Acceptance criteria:**
- Executing worker process/purge/sweep through real stack increments
  `worker_tasks_total{task,outcome}` and `document_status_transitions_total`
  counters in Redis; API `/metrics` response includes merged values with
  expected bounded labels and increments after a second task run.
- Upload/delete API request counters and status transitions appear in metrics;
  no tenant_id/document_id/api_key_id/request_id/content/document_name values
  appear in metric names/labels/text; malformed/unknown Redis fields ignored
  safely.
- Redis scrape failure behavior remains safe (unit-covered; integration
  verifies healthy path and endpoint survives when Redis key store contains
  only valid keys); existing foundation metrics assertions still pass.

**Verification:**
- `./scripts/integration-tests.sh --slice foundation --test ingest-metrics`

**Dependencies:** Tasks 14A, 14B, 15, 16, 19, 21A, 21B, 22

**Files likely touched:** `backend/tests/integration/test_ingest_metrics.py`

**Estimated scope:** S

---

### Task 25: Ingestion runbook, README, and CI model cache

**Description:** Document ingestion operations (model cache/download policy,
bucket bootstrap, worker retry/delete sweep, internal reprocess path, metrics/
audit) and add CI cache support for pinned models.

**Acceptance criteria:**
- `docs/runbooks/ingestion.md` documents exact commands for stack/bootstrap/
  migrations, bucket ensure, model cache seeding/download/failure behavior,
  worker/task names and retry/sweeper settings (including beat process launch
  and manual sweep trigger, worker concurrency 2 start), internal reprocess
  service path (no CLI/public endpoint this slice), deletion recovery,
  metrics/audit verification, and troubleshooting; notes that
  `document_status_transitions_total{status}` is a transitions counter
  approximating DECISIONS §13.3 ingestion status counts (not a gauge); no
  secrets/content in examples.
- README links ingestion spec/plan/tasks/runbook and adds local ingestion
  commands consistent with actual scripts.
- `.github/workflows/ci.yml` integration job caches `backend/.cache/models`
  keyed by lockfile/model IDs with restore-keys, keeps explicit failure if
  model download/verification fails, uploads logs artifact, and still runs same
  local scripts; `uv sync --frozen` remains.
- Docs/commands cross-checked against `--help`/scripts; YAML parse passes.

**Verification:**
- `uv --directory backend run --with pyyaml python -c "import pathlib, yaml; yaml.safe_load(pathlib.Path('../.github/workflows/ci.yml').read_text())"`
- inspect runbook/README links/commands; `./scripts/check.sh`

**Dependencies:** Tasks 19–24 (document final behavior)

**Files likely touched:** `README.md`, `docs/runbooks/ingestion.md`,
`.github/workflows/ci.yml`, `specs/02-ingestion-slice.md` (command/link sync if
needed)

**Estimated scope:** M

---

### Task 26: Ingestion gate runner slice and committed evidence

**Description:** Extend `scripts/run-gates.sh` to support an ingestion slice
(or explicitly documented ingestion evidence path) that runs unit/lint/type plus
full isolated ingestion integration gates, validates pins, and writes
committed evidence without secrets/content.

**Acceptance criteria:**
- `scripts/run-gates.sh --slice ingestion` runs `./scripts/check.sh` and
  `./scripts/integration-tests.sh --slice foundation` (all unit + foundation +
  ingestion integration tests) with existing pin validation, exits non-zero on
  any failure, and writes `evidence/YYYY-MM-DD-ingestion-gates.md` containing
  timestamp, slice, commit hash, ParadeDB/image digests, model IDs/revisions/
  cache policy, command/exit/duration rows, sanitized output excerpts, and
  Overall PASS/FAIL; existing `--slice foundation` behavior remains unchanged.
- Evidence sanitized: repo root replaced, credentials/keys/DSNs redacted, no
  document content, raw filenames, or model input text; same-day rerun
  latest-wins documented.
- Run full unit + isolated integration suite including new ingestion selectors;
  commit generated evidence referencing the pre-evidence code commit with
  follow-up evidence commit if needed; update spec command reference if it
  differs from planned contract.
- If Docker/models unavailable, script fails loudly and evidence clearly marks
  unverified failure (never green skip).

**Verification:**
- `./scripts/run-gates.sh --slice ingestion` -> exit 0, evidence file written
- `./scripts/run-gates.sh --slice foundation` -> existing foundation behavior
  remains PASS (or documented unchanged)
- inspect evidence file for required fields/no secrets/content

**Dependencies:** Tasks 19–25

**Files likely touched:** `scripts/run-gates.sh`,
`evidence/YYYY-MM-DD-ingestion-gates.md`,
`specs/02-ingestion-slice.md` (command sync if needed)

**Estimated scope:** M
