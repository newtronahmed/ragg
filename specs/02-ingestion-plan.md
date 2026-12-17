# Implementation Plan: Ingestion Slice

Status: Draft for human review (Phase 2: Plan). No implementation begins until
this plan and `specs/02-ingestion-tasks.md` are approved.

Spec: `specs/02-ingestion-slice.md` (approved 2026-12-17 with four resolved
decisions)
Project spec: `specs/00-project-spec.md`
Foundation specs: `specs/01-foundation-slice.md`, `specs/01-foundation-tasks.md`
Authority: `rag-verification/DECISIONS.md`

---

## Overview

Deliver the ingestion slice on top of the foundation: authenticated document
upload/list/delete API, private MinIO/S3 object storage, synchronous Celery
workers on a synchronous SQLAlchemy/psycopg boundary, prose parsing with
observed locators, bge token-aware chunking with 384-dim embeddings, GLiNER
entity extraction with deterministic normalization, attempt/idempotency
lifecycle, and a retryable deletion state machine.

Build order is bottom-up and fails fast on the highest-risk unknown first:
dependency/model runtime verification, pure processing modules with committed
fixtures, then persistence/lifecycle, worker tasks, API, and finally the
isolated integration harness, gate tests, docs, and evidence. No table
extraction, content/download endpoint, public reprocess endpoint, retrieval,
generation, or frontend in this slice.

---

## Architecture Decisions Applied

From `rag-verification/DECISIONS.md` and the approved slice spec:

- **Worker boundary:** Celery task functions are synchronous `def` tasks with
  `acks_late=True`, `task_reject_on_worker_lost=True`, explicit Redis
  visibility timeout, bounded retries/backoff. No async engine or event loop
  crosses the Celery boundary. Worker SQL uses a sync SQLAlchemy engine on
  psycopg; API stays async SQLAlchemy/asyncpg.
- **Tenant isolation:** API derives `tenant_id` only from the authenticated
  principal and sets transaction-local `app.tenant_id`. Process task payload
  carries only `{document_id, attempt_id}` and purge payload only
  `{document_id}`; worker resolves tenant through narrow `SECURITY DEFINER`
  helpers and then sets transaction-local `app.tenant_id`. No superuser or
  BYPASSRLS runtime connection. No expensive work inside a DB transaction.
- **Storage:** boto3 sync S3 client against MinIO local/CI; async API adapter
  uses `asyncio.to_thread`. Bucket is private; `ensure_bucket()` runs at API
  startup, worker startup, and the integration harness; failure is loud. Object
  keys are server-generated and deterministic from IDs:
  `tenants/<tenant_uuid>/documents/<document_uuid>/original` (never raw
  filenames). No presigned URLs.
- **Parsing/locators:** PyMuPDF per page for PDF with observed `page_number`;
  python-docx paragraphs with `page_number=null` and paragraph-range locator;
  plain text with section/paragraph locator and null page. Scanned/image-only
  or corrupt files fail with zero usable chunks; no fabricated page numbers.
- **Chunking/embedding:** bge tokenizer measures ~400-token chunks with ~15%
  overlap, split at page boundaries, deterministic IDs/order. `content` keeps
  full parser-observed text; `embedding_text` truncates at 512 tokens with a
  warning log. bge-small-en-v1.5 ONNX produces 384-dim non-zero vectors.
- **Entities:** GLiNER ONNX CPU only, fixed schema `organizations`, `dates`,
  `monetary_values`, `reference_ids`; raw text preserved; deterministic
  normalization only; offsets are character offsets in chunk `content`.
- **Idempotency/lifecycle:** unique `(tenant_id, content_sha256)` prevents
  duplicate work; redelivery/reprocess replaces chunks in one final transaction
  rather than appending; replacement failure keeps old indexed version;
  first-ingestion failure leaves `failed` with zero chunks. Internal
  service attempt path only; no public reprocess endpoint or CLI wrapper.
- **Deletion:** DELETE marks `deleting` and removes chunks/entities immediately,
  returns 202, enqueues purge after commit; purge deletes object then document
  row; missing object is success; retries/failures stay `deleting` with safe
  `delete_error`; stale deleting docs are re-enqueued by a sweeper using a
  narrow helper.
- **Observability:** structured safe JSON logs, audit events for upload
  accepted/rejected/duplicate, delete requested/deleted, and worker failures;
  bounded-label metrics only. Worker counters go to Redis; API `/metrics`
  merges validated Redis counters with the in-process registry.
- **Approved decisions:** pinned model IDs/revisions with configurable
  content-keyed `MODEL_CACHE_DIR` (default `backend/.cache/models`) downloaded
  on first run with loud failure and fakes in unit tests; Redis bounded worker
  metrics; internal-only reprocess path; startup + harness `ensure_bucket()`.

---

## Concrete Contracts for Implementation

These details fill in the approved spec without changing its boundaries. If a
task discovers one must change, update the spec first.

### Settings additions

Names in `.env.example` and `backend/app/core/config.py`:

- Storage/S3: existing `MINIO_ENDPOINT` (host:port), `MINIO_ROOT_USER`,
  `MINIO_ROOT_PASSWORD`, `MINIO_BUCKET`, plus `MINIO_SECURE=false` default for
  local/CI. (Reuse existing MinIO credentials locally; notes in the spec call
  for S3-compatible production settings later.)
- Upload: `MAX_UPLOAD_BYTES` default 25 MiB, `MIN_EXTRACTABLE_TEXT_CHARS`
  default 20 non-whitespace characters.
- Chunking/embedding: `CHUNK_TARGET_TOKENS=400`, `CHUNK_OVERLAP_RATIO=0.15`,
  `EMBEDDING_MAX_TOKENS=512`.
- Models: `BGE_MODEL_ID=BAAI/bge-small-en-v1.5` (pinned identifier verified in
  Task 02), `BGE_MODEL_REVISION`, `GLINER_MODEL_ID`, `GLINER_MODEL_REVISION`,
  `MODEL_CACHE_DIR=backend/.cache/models`.
- Worker: `CELERY_BROKER_URL` derived from existing Redis host/port/password if
  not explicitly set; `CELERY_VISIBILITY_TIMEOUT_SECONDS` (default 3600),
  `WORKER_TASK_MAX_RETRIES` (default 3), `WORKER_TASK_RETRY_BACKOFF_SECONDS`
  (default 30), `WORKER_CONCURRENCY=2` (documented starting point tunable by
  measurement per DECISIONS §14), `WORKER_ONNX_THREADS` (default 1),
  `DELETE_SWEEP_AFTER_SECONDS` (default 300), `DELETE_SWEEP_LIMIT` (default
  100), `DELETE_SWEEP_INTERVAL_SECONDS` (default 60).
- Sync DB URL: derived as `postgresql+psycopg://...` from existing app role
  credentials with percent-encoding; no second credential variable.

Settings validation keeps production guards and rejects invalid numeric bounds
(e.g. overlap >= target, max tokens > 512, zero limits).

### API contract details

- `POST /documents` multipart field `file` with optional `document_name`
  fallback to sanitized filename. Validation: accepted types/extensions
  `.pdf`, `.docx`, `.txt` (and matching content types); empty file -> 422;
  too large -> 413; unsupported type -> 415. Read in bounded chunks into a
  `SpooledTemporaryFile`/bounded buffer, compute SHA-256 while reading; enforce
  max bytes without unbounded memory.
- Response new upload: 201 `{document_id, document_name, status:"pending",
  duplicate:false}`; existing `(tenant_id, content_sha256)`:
  200 `{document_id, document_name, status, duplicate:true}` without storage
  write or enqueue. Lost unique-race: return existing after cleaning up the
  orphan object written by the loser.
- Upload writes object under the deterministic key, then in one tenant-scoped
  transaction inserts `documents` (`pending`), `document_attempts` (`pending`),
  audit `document.uploaded` (safe metadata `document_id`/`content_sha256` not
  raw content); enqueue only after commit with `{document_id, attempt_id}`.
- `GET /documents` returns tenant-scoped list with `id`, `document_name`,
  `status`, `error`, `delete_error`, `created_at`, `updated_at`, and active
  attempt id; never other tenants' rows.
- `DELETE /documents/{id}`: unknown/cross-tenant -> 404; already deleting ->
  202 idempotently; otherwise one transaction sets `deleting`, deletes chunks/
  entities for document, writes `document.delete_requested`, commits, enqueues
  purge, returns 202 `{document_id, status:"deleting"}`.
- All endpoints use `get_current_principal`; `tenant_id` from principal only;
  structured errors without content, keys, or stack traces.

### Worker and lifecycle details

- Migration `0003_ingestion_functions` adds:
  - `resolve_document_tenant_for_processing(document_id uuid, attempt_id uuid)
    returns uuid`: returns tenant id only when the document exists, status is
    not `deleting`, and the attempt belongs to the document; otherwise null.
  - `resolve_document_tenant_for_purge(document_id uuid) returns uuid`: returns
    tenant id only when document exists and status is `deleting`; otherwise
    null.
  - `list_stale_deleting_documents(stale_after_seconds integer, max_rows
    integer) returns setof uuid`: bounded opaque document ids in `deleting`
    status older than threshold; no tenant ids or content.
  - Functions owned by `rag_provision_owner`, `SECURITY DEFINER`, fixed
    `search_path`, execute revoked from PUBLIC and granted only to `rag_app`.
    Owner gets narrow SELECT/grants and per-command RLS policies to read
    `documents`/`document_attempts` only for these functions.
- Process task flow:
  1. Resolve tenant via helper (separate short transaction). Null -> refuse
     without retry, safe log; never trust tenant from payload.
  2. Short tenant-scoped transaction: re-read document/attempt under RLS, refuse
     if deleting/missing/mismatched; set attempt `processing`; set document
     `processing` only when it was `pending` (indexed replacement keeps
     `indexed` searchable).
  3. Outside any DB transaction: fetch object from storage, parse, chunk,
     embed, extract entities.
  4. Final tenant-scoped transaction: re-read the document row in the same
     transaction and refuse/rollback if status is `deleting` (plus verify
     attempt ownership again), then delete prior chunks/entities for the
     document, insert replacement chunks and `chunk_entities` with `entities`
     JSONB, set document `indexed` + `active_attempt_id` + clear error, mark
     attempt `succeeded`, write `document.indexed` audit (actor null, safe
     metadata counts/timings only). This closes the race where DELETE commits
     between start-processing and final write and must never resurrect chunks
     for a deleting document.
  5. Failure: permanent errors (scanned/no text, corrupt, unsupported) mark
     attempt `failed` immediately with safe bounded error and leave prior
     indexed version intact (first ingestion document becomes `failed`);
     transient errors retry with backoff up to max retries, then mark failed.
     Failure transaction never deletes prior chunks. Worker writes
     `document.processing_failed` audit safely.
- Purge task flow: resolve tenant for purge; if null and document absent treat
  as already purged (ack); delete object (not found = success) outside DB
  transaction; final tenant-scoped transaction deletes document row (cascade
  attempts/chunks/entities) and writes `document.deleted`; object/delete
  failures set safe bounded `delete_error` in a separate transaction and retry
  with backoff. Workers never mark attempted purge as non-deleting.
- Sweeper: Celery beat schedules the sync `sweep_deleting_documents` task
  every `DELETE_SWEEP_INTERVAL_SECONDS` (worker beat process, documented in
  runbook); it calls `list_stale_deleting_documents` and enqueues
  `purge_document` for each id (bounded by `DELETE_SWEEP_LIMIT`). It can also
  be invoked via an internal service/ops call for tests or manual recovery; no
  public endpoint.
- Internal reprocess: internal sync service function `create_reprocess_attempt`
  (used by tests/operations; no public endpoint and no CLI wrapper in this
  slice) creates a new `pending` attempt for an existing non-deleting document
  and enqueues process task; old chunks/status remain untouched until
  replacement succeeds.

### Metrics and audit contract

- `MetricsRegistry` allowed labels extend with bounded values: `task`
  (`process_document`, `purge_document`, `sweep_deleting_documents`), `status`
  (`pending`, `processing`, `indexed`, `failed`, `deleting`). Keep existing
  validation rejecting anything else.
- Metric names: `document_upload_requests_total{outcome}`,
  `document_delete_requests_total{outcome}`,
  `document_status_transitions_total{status}`,
  `worker_tasks_total{task,outcome}` (outcomes `started`, `success`, `error`,
  `retry`, `failed`; existing allowed outcome values reused/extended only with
  bounded enum). No tenant/document/key/request id labels.
- Worker counters written to Redis hash `ragg:metrics:worker` using validated
  fields; API `/metrics` reads that hash with a short timeout, validates keys
  through the same bounded-label guard, merges sums with in-process counters,
  and renders Prometheus text. Redis scrape failure logs a safe warning and
  does not fail `/metrics`; integration test requires healthy Redis values.
- Audit actions: `document.uploaded`, `document.rejected`, `document.duplicate`,
  `document.delete_requested`, `document.deleted`,
  `document.processing_failed`, `document.indexed`. `actor_key_id` is the API
  key id for API actions and null for worker actions. Metadata contains only
  safe ids/counts/error categories, never raw content or filenames.
- Structured logs include request id, tenant id when authenticated, opaque
  document/attempt ids, timings, counts, error category; never content,
  excerpts, raw filename as content, keys, headers, cookies, or query text.

### Test harness details

- Extend `scripts/integration-tests.sh` selectors: `ingest-api`,
  `ingest-worker`, `ingest-deletion`, `ingestion-gate`, `ingest-metrics`.
  Default `tests/integration` continues to run everything (including new
  tests), and all tests refuse to skip when Docker/Postgres/Redis/MinIO or
  pinned model files are unavailable.
- Isolated env exports `MODEL_CACHE_DIR` (default
  `$ROOT_DIR/backend/.cache/models`; CI can restore a cache keyed by
  `uv.lock` + model ids). Tests run API/worker in-process against the isolated
  stack, with real PostgreSQL/Redis/MinIO and real bge/GLiNER models loaded
  from the cache; first run downloads pinned revisions and fails loudly if
  unavailable.
- Committed fixtures under `tests/fixtures/ingestion/` plus ground-truth JSON:
  plain text, text PDF (single/multi-page), table/multi-column text PDF
  best-effort, DOCX with known paragraph ranges, image-only PDF, corrupt PDF.
  Fixtures are synthetic and generated deterministically by a script; no
  copyrighted or production content.

---

## Dependency Graph and Sequence

```
Phase A: T01 deps/config ── T02 model spike ── T03 storage adapter
                              └── T04 fixtures
Phase B: T05 parsers ── T06 chunking ── T07 embedding ── T08 entities ── T09 pipeline
Phase C: T10 migration helpers ── T11 sync DB + transition rules ── T12 lifecycle SQL
                                  └── T13 Celery config ── T15 worker metrics store ── T14A process task
                                  │                                                  └── T14B purge/sweep tasks (needs 12,15)
                                  └── T18 audit/log helpers (integration point for 12,14A/B,16)
Phase D: T16 document API (needs 11,18 helpers) ── T17 API startup wiring
Phase E: T19 integration harness ── T20 API integration
                                    ├── T21A worker process integration
                                    │     └── T21B worker failure/refusal integration
                                    ├── T22 deletion integration (needs 21A/21B)
                                    ├── T23A Gate 5 prose matrix
                                    ├── T23B Gate 5 lifecycle + Gate 6 isolation
                                    └── T24 metrics integration
          T25 docs/runbooks/CI cache (after 19–24)
          T26 ingestion gate runner/evidence (after 19–25)
```

Bottom-up rationale:

- T01/T02 come first because new dependencies and ONNX model/runtime/cache
  behavior are the main fail-fast unknowns; if the pinned CPU ONNX path cannot
  be verified, stop and update the spec/decision record before building
  wrappers.
- Pure processing tasks T05–T09 are independent of DB/API and can run in
  parallel once fixtures/dependency contracts are fixed; each uses injected
  fake tokenizers/embedders/extractors in unit tests.
- T10–T12 persistence must precede worker integration; T13 and T15 can start
  once Task 01 config is fixed, then T14A/T14B use the metrics interface and
  Task 18 helpers.
- T16/T17 API depends on lifecycle/storage/worker dispatcher interfaces and
  Task 18 helpers; T16 can start once interfaces are fixed.
- T19 harness extension precedes all integration tests; T20–T24 are
  integration gate tasks (with T21A/B and T23A/B split); T25 docs/CI and T26
  gate evidence follow after gates pass.

---

## Work Packages (expanded into tasks in `specs/02-ingestion-tasks.md`)

### T1 — Dependencies, model spike, storage, fixtures (Tasks 01–04)

- Add known ingestion deps to `backend/pyproject.toml` (boto3, celery[redis],
  redis, python-multipart, PyMuPDF, python-docx, FastEmbed, psycopg[binary])
  and commit `uv.lock`; extend `Settings` and `.env.example`; ignore local
  model cache. Task 02 spike runs candidate GLiNER ONNX CPU packages via a
  temporary `uv run --with` mechanism, then pins the verified packages into
  `pyproject.toml`/`uv.lock` as a follow-up edit within Task 02.
- Run a pinned model/runtime/cache spike on CPU: load bge tokenizer/embedder
  (384 dims, 512 tokens) and GLiNER with fixed schema via ONNX, verify cache
  reuse/offline second run, record exact model IDs/revisions/package versions
  and timings in `evidence/ingestion-model-spike.md`.
- Implement sync S3 adapter + async wrapper + `ensure_bucket()` private bucket
  and server object key helper; unit tests use fake boto3 client.
- Commit deterministic synthetic fixtures and ground-truth JSON.

### T2 — Pure processing modules (Tasks 05–09)

- PyMuPDF/python-docx/text parsers with observed locators, scanned/corrupt
  detection, page-boundary segmentation, zero-chunk failure semantics.
- Token-aware chunking using injected bge-tokenizer protocol for unit tests;
  400/15% budget, page boundaries, deterministic IDs/order, embedding_text
  truncation at 512 with warning flag.
- Embedding wrapper (FastEmbed bge-small-en-v1.5, pinned cache, 384 dims,
  injectable fake) and GLiNER entity wrapper (fixed 4-type schema, injectable
  fake, deterministic date/money/reference normalization, offsets) +
  in-memory pipeline orchestrator returning immutable results or typed
  processing errors.

### T3 — Persistence boundary, migration, lifecycle (Tasks 10–12)

- Migration `0003_ingestion_functions` adds worker resolution/purge/sweep
  helpers with owner/grants/RLS policies, tested later in integration.
- Sync psycopg engine/session + transaction-local tenant context; pure
  attempt/document transition rules; SQL lifecycle service for worker start/
  final replacement (re-checking not-deleting in the same transaction),
  failure recording, delete-mark + chunk removal on purge finalization, and
  internal reprocess attempt creation. API async upload/list/delete service
  lands in Task 16. No inference inside transactions; sync pool-reuse safety
  proven against real DB in Task 21A.

### T4 — Celery worker configuration and metrics (Tasks 13, 15, 14A, 14B)

- Sync Celery app config with acks-late, worker-loss rejection, visibility
  timeout, bounded retries/backoff, concurrency 2 start/ONNX threads 1, beat
  schedule for the sweeper, task signatures carrying only IDs.
- Redis bounded worker counter store + API `/metrics` merge with shared label
  validation; unit tests for validation/merge and no forbidden labels.
- Task 14A: `process_document` task with injected dependencies, startup bucket
  ensure, failure classification/retries, final replacement (including
  deleting re-check), audit/metrics.
- Task 14B: `purge_document` and `sweep_deleting_documents` tasks with
  delete-error retry/backoff, missing-object success, bounded sweep, and
  audit/metrics.

### T5 — Document API and startup wiring (Tasks 16–17)

- FastAPI router for upload/list/delete with principal auth, validation,
  SHA-256 idempotency/race cleanup, bounded temp storage upload, post-commit
  enqueue, 404 cross-tenant semantics, audit/metrics/logging.
- App lifespan `ensure_bucket()` and injectable dispatcher/storage/Redis
  clients in `app.state`; worker startup bucket ensure in Task 14A; startup
  failures loud.

### T6 — Ingestion observability and audit completion (Task 18)

- Audit helper actions and safe metadata for API/worker events; log redaction
  tests including filenames/content; metrics label additions and tests
  ensuring no tenant/document/key/request IDs or content leak into metrics,
  logs, audit metadata, or evidence.

### T7 — Harness and integration gates (Tasks 19–24, including 21A/B and 23A/B)

- Extend `integration-tests.sh` selectors/env/model cache; tests run in-process
  API/workers against isolated pinned Postgres/Redis/MinIO and real models.
- Integration coverage: API contract/idempotency/isolation/storage privacy/
  audit; worker parsing/locators/embeddings/entities/sync pool reuse/
  replacement/redelivery/scanned/corrupt/non-transaction inference and failure/
  refusal paths; deletion state machine/sweeper/retry/audit; Gate 5 prose
  subset and Gate 6 isolation fixtures; worker metrics visible in `/metrics`
  with bounded labels.

### T8 — Docs, gates, evidence (Tasks 25–26)

- Update README, ingestion runbook (models cache, bucket setup, worker/retry/
  delete sweeper beat schedule and manual ops trigger, internal reprocess
  service path, transitions-counter mapping note, CI model cache), and gate
  script/evidence support.
- Run full unit + isolated integration gates; record evidence summary without
  secrets/content and open final PR review.

---

## Checkpoints

### Checkpoint 1 — after Tasks 01–04 (Phase A)

- [ ] Dependencies resolve with committed `uv.lock`; settings/unit tests green.
- [ ] Model spike verifies pinned ONNX CPU path, cache reuse, 384 dims, fixed
      GLiNER schema; exact versions/model IDs recorded; no silent skips.
- [ ] Storage unit tests prove private bucket ensure, deterministic server key,
      put/get/delete/not-found and async wrapper behavior.
- [ ] Synthetic fixtures and ground truth committed; no production/copyrighted
      content.

### Checkpoint 2 — after Tasks 05–12 (Phases B–C)

- [ ] Parser/chunker/embedding/entity/pipeline unit tests use fakes/fixtures
      and prove page/locator/truncation/normalization determinism.
- [ ] Migration 0003 functions/grants/policies reviewed; sync engine and
      lifecycle state rules tested; replacement/delete transitions proven.
- [ ] No transaction wraps inference/parsing code paths; payloads contain only
      IDs.

### Checkpoint 3 — after Tasks 13–18 (including 14A/B)

- [ ] Celery config/beat schedule/settings tests pass; process and purge/sweep
      task failure/permanent/transient paths and audit events tested with fakes.
- [ ] Upload/list/delete route unit tests cover validation, idempotency/race,
      auth/isolation, post-commit enqueue, 202 deletion, and request/status
      metric increments.
- [ ] Startup bucket ensure and Redis metrics merge reviewed; observability
      redaction/label tests green.

### Checkpoint 4 — after Tasks 19–26 (Phase E)

- [ ] Isolated integration suite runs all existing foundation tests plus
      ingestion selectors with pinned models/storage; no test skips when
      prerequisites missing.
- [ ] Gate 5 prose subset, Gate 6 isolation, deletion state machine, worker
      replacement/redelivery/refusals, sync pool reuse, real 384-dim
      embeddings/entities, and metrics checks pass with recorded transcripts.
- [ ] Runbooks/docs updated; evidence summary committed with commit hash/image
      digests and no secrets/content; human review closes slice.

---

## Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Pinned GLiNER/bge ONNX CPU runtime unavailable or model download/cache unstable | High | Task 02 spike first; pin model IDs/revisions/package versions; fail loudly; update spec/DECISIONS before changing framework; cache in CI/harness |
| New heavy dependencies bloat or break lock/platform installs | Medium | Add only needed packages, commit lock early, verify `uv sync --frozen` + install on CI Python 3.12; no GPU/torch dependency unless approved |
| Worker SECURITY DEFINER resolution helpers leak data or fail under forced RLS | High | Narrow function signatures/returns, fixed search_path, revoke PUBLIC, grant only rag_app, owner policies only for lookup, integration role/behavior tests |
| Inference or storage I/O accidentally inside DB transaction | High | Lifecycle/task code structure separates phases explicitly; unit tests with session event/transaction spies and integration checks; document in tasks |
| Retry/redelivery appends chunks or loses prior indexed version | High | Final transaction deletes prior chunks/entities first and swaps atomically; replacement failure preserves indexed state; integration redelivery/reprocess tests |
| Deletion partial failure or crash between commit and enqueue leaves stuck rows | Medium | Deleting state + sweeper helper/task, missing-object success, retryable order, tests for both partial orderings and stale sweep |
| Upload race/duplicate or orphan objects | Medium | Unique constraint + cleanup loser object; idempotency tests concurrent requests; server deterministic key |
| Model download slows/flakes CI integration | Medium | Cache directory/pin, GitHub Actions cache keyed by lock+model ids, explicit failure not skip; timeouts documented |
| Metrics Redis unavailable or high-cardinality leak | Medium | Shared bounded label validation, bounded key scan/parse, safe scrape failure behavior, unit tests reject forbidden labels; healthy Redis integration assertion |
| Fixture drift or copyright issues | Medium | Deterministic generator script + ground truth JSON checked in tests; synthetic content only; unit checks fixture hashes/text |

---

## Parallelization Opportunities

Safe to parallelize after Task 01 contracts (config/settings) and Task 04
fixtures:

- Tasks 03 storage adapter, 04 fixtures, and 05–09 pure processors touch
  separate modules; unit tests use fakes so they do not need DB/Redis/models
  except Task 02/07/08 real-model integration later.
- After Task 10–12 interfaces are fixed: Task 13 Celery config and Task 15
  metrics/API merge can proceed, then T14A/T14B tasks; one writer per shared
  file; main session integrates `app/main.py` wiring.
- Tasks 16 API and 18 helper work can run alongside 14A/B with explicit shared
  helper ownership (metric/audit helpers owned by 18, consumed at integration
  points).
- Integration tests 20–24 can be written in parallel after harness Task 19,
  then run sequentially in CI/gate script.

Must be sequential:

- Task 01 → Task 02 → model-dependent wrappers/integration.
- Task 10 migration → lifecycle SQL/integration tests; Task 19 harness before
  DB integration selectors run.
- API/worker/lifecycle implementations before integration gates and docs
  evidence.

Work packet rule: one writer per file area; subagents report command output;
main session verifies gates, records evidence, and integrates.

---

## Done Criteria for the Plan Phase

- [ ] Human reviews and approves this plan.
- [ ] `specs/02-ingestion-tasks.md` expands work packages into right-sized tasks
      with acceptance criteria, verification commands, dependencies, files, and
      sizes (no XL tasks).
- [ ] No implementation code before Phase 3 tasks are approved.
