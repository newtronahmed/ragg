---
title: "Product Requirements & Solution Architecture"
subtitle: "Hybrid RAG & NLP Extraction Platform — Revised v1"
date: "2026-12-15"
---

# Document control

- **Status:** Revised PRD, aligned with `rag-verification/DECISIONS.md`.
- **Supersedes:** the original PRD PDF where this document conflicts with it.
  The original file is preserved unchanged.
- **Evidence baseline:** `rag-verification/REPORT.md` (claim ledger, harness
  results, and measured failures). Unverified claims from the original PRD are
  not repeated here as facts; they are marked as targets to measure.
- **Working target for v1:** 20 tenants (skewed: one or two large, a long tail
  of small), approximately 1M chunks, 3 QPS peak, 4 vCPU for API + ONNX
  inference, 2 vCPU for the Celery worker.

# 1. Executive Summary & Architectural Vision

## 1.1 Purpose and business drivers

This specification defines the product requirements and technical architecture
for an enterprise Retrieval-Augmented Generation (RAG) and document
intelligence platform. The goal is low-hallucination, low-latency answers over
unstructured document corpora, with every assertion anchored to verifiable
parser-observed source locations and structured metadata, suitable for legal,
financial, and compliance workloads.

## 1.2 Core engineering philosophy

The platform combines static structured extraction at ingestion time with
hybrid retrieval and local neural reranking at query time:

- Dense vector search and BM25 full-text search live in a single PostgreSQL
  instance powered by ParadeDB (`pg_search` and `pgvector`), with no
  multi-database synchronization.
- Local CPU-optimized ONNX models perform embeddings, reranking, and entity
  extraction on commodity CPUs; text generation is delegated to Groq LPU
  inference (`openai/gpt-oss-20b`).
- All tenant-scoped data is isolated by per-tenant physical partitions, forced
  Row-Level Security, and transaction-local tenant context derived from an
  authenticated principal.
- Grounding claims are treated as measurable: citation validity is validated
  deterministically; citation coverage and support are evaluated against
  separately held-out labelled data.

## 1.3 Bottlenecks addressed

- **Ingestion/query decoupling:** parsing, table extraction, chunking,
  GLiNER entity extraction, and embedding run asynchronously in Celery workers
  backed by Redis. Expensive work happens outside database transactions.
- **Semantic vs. lexical gaps:** dense HNSW vector search is fused with BM25
  via SQL Reciprocal Rank Fusion (`k = 60`).
- **Contextual noise:** an INT8 ONNX MiniLM cross-encoder rescores candidate
  chunks jointly with the query and selects the top 5 passages.
- **Multi-tenant recall and isolation:** `document_chunks` is LIST-partitioned
  by `tenant_id`, with a per-partition HNSW index and BM25 declared once on the
  partitioned parent (ParadeDB 0.24.1 auto-attaches child BM25 indexes);
  explicit parameterized tenant filters allow exact partition pruning, and RLS
  is the backstop.
- **Cost:** no dedicated GPU spend for retrieval, reranking, or extraction;
  synthesis uses an external LPU API.

# 2. Functional Requirements

| ID | Requirement | Description | Priority |
|---|---|---|---|
| FR-01 | Asynchronous document ingestion | Ingest PDF, DOCX, and plain text via S3-compatible MinIO storage, queuing background processing without blocking synchronous HTTP. | High |
| FR-02 | Entity extraction | Extract fixed-schema structured entity spans at ingestion using GLiNER (ONNX CPU) into JSONB and a relational `chunk_entities` table; BERT extraction is dropped. | High |
| FR-03 | Unified hybrid search & RRF | Execute dense HNSW vector search and BM25 full-text search with RRF (`k = 60`) per tenant partition; return top candidates for reranking. | High |
| FR-04 | CPU neural reranking | Rescore candidates using a local INT8 ONNX MiniLM cross-encoder with a 512-token pair budget accounting for the query; select top 5. | High |
| FR-05 | Grounded citation generation | Synthesize strictly from reranked context; emit `[Source N]` inline markers; run pre-generation refusal gate and post-generation citation validation; support SSE streaming. | High |
| FR-06 | Multi-tenant data isolation | Enforce strict tenant isolation using per-tenant LIST partitions, explicit authenticated tenant filters, forced RLS, transaction-local tenant context, and non-superuser roles. | Critical |
| FR-07 | Basic table extraction (v1 milestone) | Extract basic PDF and DOCX tables as Markdown, plain-string cell values, atomic rows, repeated headers, page-scoped PDF table segments, structured locators. | High |
| FR-08 | Entity filtering (v1 milestone) | Optional entity filter over normalized/raw entities, applied inside both vector and BM25 branches before ranking. | Medium |
| FR-09 | Multi-turn conversations (final v1 milestone) | Persist conversations/messages, rewrite follow-up queries, snapshot citations per assistant message, expose conversation API. | High |
| FR-10 | Source access | Authenticated streaming endpoint for opening/downloading originals; open PDF at real page in new tab; download attachment; never use presigned URLs. | Medium |
| FR-11 | Audit and observability | Structured logs, append-only `audit_events`, Prometheus `/metrics` with bounded labels; no answer/document content/credentials in logs. | High |

## 2.1 Requirement details

### FR-01 Ingestion

- Upload to `POST /documents` (multipart, tenant from API key).
- Store object in private MinIO bucket, create `documents` row, enqueue Celery
  task carrying only `document_id` and `attempt_id`.
- Worker resolves tenant via a narrowly scoped `SECURITY DEFINER` lookup and
  sets transaction-local tenant context before reading the document.
- Duplicate bytes for the same tenant (`tenant_id`, `content_sha256`) return the
  existing document.
- Celery uses `acks_late=True`, `task_reject_on_worker_lost=True`, an explicit
  visibility timeout, and bounded retries; exhausted retries mark the attempt
  failed.

### FR-02 Entity extraction

- Model: GLiNER only, ONNX CPU. Fixed v1 schema: organizations, dates, monetary
  values, domain reference IDs (contract numbers, SKUs).
- `raw_text` always preserved. Deterministic normalization only: ISO dates when
  unambiguous; `{amount, currency}` only when currency is explicit; null when
  ambiguous.
- `chunk_entities` stored in the same transaction as chunks.
- Consumers: citation drawer chips; optional entity filter.

### FR-03 Hybrid search

- HNSW cosine index on each partition's `embedding`; BM25 index declared once
  on the partitioned parent via the documented ParadeDB 0.24.1 API, which
  auto-attaches child BM25 indexes per partition.
- Explicit parameterized `tenant_id` predicate for partition pruning.
- Vector and BM25 branches each return candidates; RRF (`k = 60`) fuses;
  fused candidate list goes to reranker.
- `SET hnsw.iterative_scan = 'relaxed_order'` retained only as an optional
  safety net, not the critical path. Actual recall must be measured per tenant
  against exact kNN before relying on it.

### FR-04 Reranking

- Local INT8 ONNX MiniLM cross-encoder; singleton warmed at API startup.
- Top 5 reranked chunks passed to generation.
- API ONNX capacity: 2 Uvicorn workers, own warmed sessions, intra-op 2
  threads, inter-op 1, per-process semaphore/bounded executor; tune from
  latency benchmarks.

### FR-05 Grounded generation

- SSE `/ask` event grammar:
  - `sources` — eligible citation metadata after rerank, before LLM.
  - `token` — answer deltas only.
  - `done` — usage, actually cited sources, conversation/message IDs.
- Groq `openai/gpt-oss-20b`: `stream=True`, `reasoning_effort="low"`,
  explicit `max_completion_tokens`; reasoning tokens captured separately and
  never forwarded.
- Pre-generation refusal gate: top rerank score (sigmoid scale, provisional
  0.35 pending calibration) below threshold → refusal without LLM call.
- Post-generation validation: parse `[Source N]`; return only cited sources;
  no valid citation → refusal; out-of-range markers stripped/logged.
- No answer text rewriting after streaming; original rerank IDs preserved.

### FR-06 Tenant isolation

- API key resolved to tenant via `AuthPrincipal` interface (JWT replaceable
  later); tenant never read from request body.
- Transaction-local `set_config('app.tenant_id', $tenant_id, true)` on every
  request transaction.
- RLS enabled and `FORCE`d on all tenant tables.
- No default partition; unprovisioned tenant inserts fail loudly.
- Child partitions have no direct grants for `rag_app` and also enforce the
  same RLS policy.

### FR-07 Basic tables

- Parsing: PyMuPDF `find_tables()` for PDFs, `python-docx` table objects for
  DOCX.
- Plain-string cell values, no numeric/date/currency normalization.
- Markdown serialization with escaped Markdown characters and consistent empty
  cells.
- Rows atomic; split only between rows; header repeated on continuation chunks;
  never merged with prose.
- PDF tables page-scoped; multi-page table becomes separate page segments
  retaining `table_index`.
- Locators: PDF `{type:"table", table_index, page}`; DOCX
  `{type:"table", table_index}`.
- Original untruncated row retained in `content`; only `embedding_text`
  truncated at embedder 512-token ceiling with warning.
- Out of v1: OCR, borderless-table guessing, advanced merged-cell
  reconstruction, spreadsheet-style type inference.

### FR-08 Entity filter

- Applied inside both vector and BM25 CTEs before ranking, never post-filter.
- Type dropdown; value/range only when `normalized` exists; raw-text substring
  otherwise. Empty by default.

### FR-09 Multi-turn

- `conversations` and `messages` under RLS.
- Assistant message stores citation snapshot (label, document name, locator,
  excerpt). Deleted document renders "document deleted" with actions disabled.
- Query rewriting to a standalone retrieval query via Groq
  (`reasoning_effort="low"`); fallback to raw query on failure/timeout.
- Last 6 messages (3 exchanges) sent to rewrite/generation; older messages
  remain visible but not sent.
- Conversation delete cascades messages.

### FR-10 Source file access

- `GET /documents/{id}/content?disposition=inline|attachment` authenticated and
  tenant-checked; streams from MinIO; no presigned URLs.
- `X-Content-Type-Options: nosniff`; content type from stored document kind;
  DOCX always attachment; RFC 5987 filename.
- Open PDF in new tab with `#page=<n>` only when real page exists; DOCX/text
  only where browser supports otherwise fallback; download uses attachment.

### FR-11 Audit / observability

- Structured JSON logs; `audit_events` append-only; Prometheus `/metrics`.
- Query text logging off by default; `EVAL_LOG_QUERIES=false`; production
  startup rejects `true`.
- No generated answer text, document content, API keys, authorization headers,
  or cookies in logs.
- Metric labels bounded enums only; never tenant/request/document/key IDs.

# 3. Non-Functional Requirements

| Requirement | Target | Status / note |
|---|---|---|
| Retrieval + rerank latency | Measure p95 on 4 vCPU at 3 QPS; original 150 ms is a target to validate/renegotiate | Measured gate; not assumed |
| First-content-token latency | Measure separately from full-answer latency | Reasoning model; 200 ms target renegotiated from measurement |
| Full-answer latency | Report measured | Not assumed |
| Ingestion scalability | Async Celery workers; horizontally scalable; expensive work outside DB transactions | Required |
| Data consistency | Single-store PostgreSQL ACID for chunks/entities/conversations; retryable state machines for MinIO deletion | Required |
| Tenant isolation | Partitions + forced RLS + transaction-local context + role separation | Critical |
| Dedicated GPU spend | $0 for retrieval/reranking/extraction (ONNX CPU); Groq utility API usage | Required |
| Grounding claims | Citation validity deterministic; coverage/support evaluated on held-out labelled set | No unsupported "near-zero hallucination" claim |
| Recall | Recall@25 >= 0.90 at target tenant sizes vs exact kNN | Gate 2; measure per tenant |

# 4. Technology Stack & Bill of Materials

| Layer | Selected technology | Role / notes |
|---|---|---|
| Frontend | Next.js / React / Tailwind CSS | UI, SSE streaming, citation drawer; Next.js server routes proxy API and hold API key server-side. |
| API gateway/backend | Python / FastAPI / Uvicorn | REST + SSE; 2 Uvicorn workers; auth resolver; transaction-local tenant context. |
| Object storage | MinIO (S3 API compatible) | Raw files, private bucket; accessed only through API; ops-provided credentials. |
| Task queue | Celery + Redis | Async ingestion and deletion cleanup; `acks_late`, retries, auth enabled Redis. |
| Database engine | ParadeDB 0.24.1 for PostgreSQL 16, pinned by digest | Single store for relational metadata, JSONB, `pgvector` HNSW, `pg_search` BM25. |
| Schema migrations | Alembic | Runs as non-superuser schema owner `rag_migrator`. |
| Embedder | `bge-small-en-v1.5` | 384 dimensions, 512-token window, local CPU ONNX/FastEmbed; replaces MiniLM for embedding. |
| Chunker | Token-aware | ~400 tokens with ~15% overlap measured with bge tokenizer; page-boundary split for prose. |
| Reranker | `Xenova/ms-marco-MiniLM-L-6-v2` INT8 ONNX | CPU, 512-token pair budget including query; top 5. |
| Ingestion NER | GLiNER ONNX CPU only | Fixed schema; BERT dropped. |
| Document parsers | PyMuPDF + `python-docx` + plain text | Parser-observed locators; no fabricated page numbers. |
| LLM inference | Groq API `openai/gpt-oss-20b` | `stream=True`, `reasoning_effort="low"`, `max_completion_tokens`; reasoning separated. |
| Observability | Structured logs + PostgreSQL `audit_events` + Prometheus `/metrics` | Bounded labels; redaction rules. |

# 5. Data Model & Storage

## 5.1 Core tables

- `tenants` (`id UUID`, metadata, created_at)
- `api_keys` (`id`, `tenant_id`, key hash SHA-256, `revoked_at`, last-used)
- `documents` (`id`, `tenant_id`, `document_name`, `content_sha256`, `status`
  in `pending|processing|indexed|failed|deleting`, `error`, active attempt
  metadata, `delete_error`, timestamps); unique `(tenant_id, content_sha256)`
- `document_attempts` (`id`, `document_id`, `status` in
  `pending|processing|failed|succeeded`, `error`, timestamps)
- `document_chunks`: LIST partitioned by `tenant_id`; columns include `id`,
  `tenant_id`, `document_id`, `document_name`, `page_number` nullable,
  `locator JSONB`, `entities JSONB`, `content TEXT` (complete source),
  `embedding_text TEXT` (bounded embedder input), `embedding vector(384)`,
  `created_at`
  - Per partition: HNSW cosine index; BM25 index declared once on parent
    (auto-attaches child BM25 indexes for existing/future partitions)
  - No default partition; UUID-derived partition names
- `chunk_entities` (`chunk_id`, `tenant_id`, `type`, `raw_text`,
  `normalized JSONB` nullable, offsets); `(tenant_id, type)` and GIN indexes
- `conversations` and `messages` with citation snapshot JSONB, tenant-scoped RLS
- `audit_events` append-only; `rag_app` INSERT + tenant-scoped SELECT only;
  UPDATE/DELETE/TRUNCATE revoked; trigger rejects mutation
- `document_chunks` and all tenant tables have forced RLS.

## 5.2 Roles

- **`rag_app`** — API + worker runtime; non-superuser, non-owner, no
  `BYPASSRLS`; tenant-scoped grants only.
- **`rag_migrator`** — Alembic schema owner; non-superuser, no `BYPASSRLS`;
  never serves traffic.
- **`rag_provisioner`** — admin CLI login only; no direct table rights; EXECUTE
  on `SECURITY DEFINER` provisioning/deprovisioning functions owned by non-login
  role; functions create partition + indexes + tenant + first key atomically.
- **Superuser** — initial cluster bootstrap only (roles, DB, extensions); never
  used by API/worker/routine provisioning.

## 5.3 Partition and provisioning invariant

- `provision_tenant(uuid)` atomically: inserts tenant, creates partition and
  HNSW index (parent BM25 declaration auto-attaches child BM25 index), mints
  first API key, writes audit event.
- `deprovision_tenant(uuid)` drops partition and revokes keys.
- Concurrent provisioning is idempotent/no-op; partial failure leaves nothing.
- Startup health check verifies every tenant has its partition and RLS is
  enabled/forced; refuses healthy if connected role is superuser or has
  `BYPASSRLS`.
- `rag_app` has no grants on child partitions directly; partitions also enforce
  RLS policy defensively.

# 6. Ingestion Pipeline

1. Client uploads to `POST /documents`; tenant resolved from API key.
2. API streams bytes to MinIO private bucket; writes `documents` row (pending)
   and attempt; enqueues task with only `document_id` and `attempt_id`.
3. Worker resolves tenant via narrow `SECURITY DEFINER` lookup; sets
   transaction-local context; re-reads document under RLS; aborts if deleting
   or missing.
4. Worker fetches bytes from MinIO and performs parsing, table extraction,
   chunking, GLiNER, normalization, and embedding **outside** any DB
   transaction.
5. Final single transaction:
   - delete prior chunks/entities for the document;
   - insert replacement chunks (with `content`, `embedding_text`, embedding,
     locators, entities) and `chunk_entities`;
   - update document status `indexed` and active attempt.
   MVCC preserves old rows until commit; failed transaction leaves prior
   indexed state intact. First ingestion failure leaves `failed` and zero
   usable chunks.
6. Reprocessing: old version stays searchable while new attempt runs; failed
   replacement records failed attempt but keeps document indexed on old version.

## 6.1 Deletion state machine

1. `DELETE /documents/{id}` transaction sets status `deleting`, deletes chunks
   and entities immediately so document disappears from retrieval; returns 202.
2. Enqueue `purge_document` after commit; sweeper re-enqueues stale deleting
   documents (covers crash between commit and enqueue).
3. Worker deletes MinIO object (missing object = success); then deletes
   `documents` row (or marks retained per retention policy).
4. Failures remain `deleting` with `delete_error`, retry with backoff;
   `GET /documents` exposes status; content endpoint returns 410 while deleting.
5. Safe both partial-failure orderings.

## 6.2 Ingestion invariants

- Idempotent re-upload by `(tenant_id, content_sha256)`.
- Redelivered task replaces, never appends.
- Parsed locators must be genuinely observed: PDF real pages; DOCX paragraph
  ranges; null page where no page exists.
- Scanned/no-extractable-text PDFs fail with "no extractable text" and produce
  zero chunks.

# 7. Parsing, Tables, Chunk Budget & Context

## 7.1 Parsing and locators

- PDF: PyMuPDF page by page.
- DOCX: `python-docx` paragraphs/tables.
- Plain text: one document with paragraph/section locator.
- Prose split at page boundaries before chunking: no prose chunk spans two
  pages.

## 7.2 Tables (v1 milestone)

- Basic only: PyMuPDF `find_tables()`, Python DOCX tables.
- Plain-string cell values; no normalization.
- Markdown serialization, escaped special characters, consistent empty cells.
- Atomic rows, header repeated per continuation chunk, never merged with prose.
- PDF tables page-scoped; multi-page tables split per page retaining table
  index.
- Structured locators as above.
- Full untruncated row preserved in `content`; `embedding_text` truncated at
  512-token ceiling with warning logged.

## 7.3 Chunk representations and budgets

- Chunk budget ~400 tokens with ~15% overlap using bge tokenizer.
- `content`: complete parser-observed text used as source representation.
- `embedding_text`: bounded text actually passed to embedder.
- Generation prompt budget: per-chunk cap 400 tokens using generation tokenizer;
  top-5 source block cap 2,000 tokens; truncation marked and logged; citation
  drawer excerpt equals text passed to model; full content remains stored.
- Reranker pair budget: 512 tokens including query.

# 8. Query, Retrieval, Reranking & Generation Flow

1. Client calls `POST /ask` (SSE) with query and optional `conversation_id`,
   authenticated by API key.
2. FastAPI resolves tenant, opens transaction, sets local tenant context.
3. For multi-turn, rewrite last 6 messages + current message into standalone
   retrieval query via Groq; fallback raw query on failure/timeout.
4. Hybrid SQL per partition:
   - vector branch: explicit `tenant_id` + HNSW embedding search;
   - BM25 branch: explicit `tenant_id` + ParadeDB `@@@` / `pdb.score(id)`;
   - optional entity filters applied inside both branches before ranking;
   - RRF (k=60) fuses; no post-filtering top-K.
5. Rerank candidates with ONNX MiniLM cross-encoder; top 5.
6. Pre-generation gate: if top score (sigmoid scale, provisional threshold 0.35)
   below threshold, emit refusal without Groq.
7. Emit SSE `sources` with eligible citation metadata.
8. Call Groq streaming with strict system prompt (answer only from supplied
   context, include `[Source N]`, refuse if insufficient evidence,
   temperature=0.0); stream only content deltas as `token` events.
9. Post-generation: validate citation markers; return only cited sources;
   uncited answer → refusal; out-of-range markers stripped/logged.
10. Persist assistant message + citation snapshot in conversations/messages.
11. Emit `done` with usage, final citations, conversation/message IDs.

## 8.1 Guardrail metrics

- **Citation validity:** deterministic gate — all markers reference eligible
  sources; all returned sources cited; zero invalid markers surviving.
- **Citation coverage:** evaluation metric — share of factual claims with a
  citation.
- **Citation support/faithfulness:** evaluation metric — cited evidence entails
  the claim (human-labelled or separately validated evaluator).
- Calibration dataset: 60 calibration (30 answerable / 30 unanswerable) +
  40 held-out (20/20), representative document types and tenant distributions.
  Threshold selected only on calibration; Gate 4 reports held-out; track false
  refusals and false answers separately. Baseline of 100 is preliminary, not
  strong statistical evidence.

# 9. API Surface

## 9.1 Core endpoints

| Endpoint | Method | Purpose |
|---|---|---|
| `/documents` | POST | Multipart upload; returns document id/status |
| `/documents` | GET | List tenant documents/statuses including deletion state |
| `/documents/{id}` | DELETE | Start retryable deletion; 202 |
| `/documents/{id}/content` | GET | Stream original inline/attachment; authenticated; 410 while deleting |
| `/ask` | POST | SSE query; `{query, conversation_id?}` |
| `/health` | GET | Liveness/readiness plus role/partition invariants |
| `/metrics` | GET | Prometheus metrics; internal network only |

Conversation endpoints (multi-turn milestone):

| Endpoint | Method | Purpose |
|---|---|---|
| `/conversations` | POST | Create empty tenant conversation |
| `/conversations` | GET | List tenant conversations |
| `/conversations/{id}` | GET | Metadata + messages + citation snapshots |
| `/conversations/{id}` | DELETE | Delete conversation and cascade messages |
| `/ask` | POST | Optional `conversation_id`; unknown/foreign returns 404 |

SSE events: `sources`, `token`, `done`. `done` includes `conversation_id`, user
message ID, assistant message ID.

Provisioning is admin CLI only, not HTTP.

## 9.2 Auth and browser session

- Per-tenant API keys sent as Bearer to API.
- Browser submits key over HTTPS to Next.js server route; server verifies and
  stores session; browser receives only `HttpOnly`, `Secure`, `SameSite=Strict`
  cookie. All API/SSE/file requests proxied by Next.js route handlers adding
  Authorization server-side. Nothing in localStorage/sessionStorage.
- Logout clears session/cookie.
- `AuthPrincipal` interface preserves future JWT swap.

# 10. Frontend Requirements

- API-key entry via server route.
- Upload view with document statuses and failure reasons.
- Ask view consuming SSE; single-question then multi-turn milestone.
- Citation drawer:
  - pending eligible sources on `sources`;
  - cited sources marked as markers appear;
  - on `done`, uncited sources removed; original source IDs preserved;
  - entry: label, document name, real locator (page / paragraph range / table
    locator), exact model excerpt, entity chips;
  - marker click opens/highlights drawer entry; entry click highlights markers;
  - per-message citations in multi-turn; refusals show none;
  - mobile bottom sheet.
- Open original: new tab inline for PDF with `#page=<n>` when real page exists;
  DOCX/text only where browser supports, else disabled/fallback.
- Download original: attachment disposition from same endpoint.
- Out of v1: embedded viewer, in-app original preview.

# 11. Security, Roles & Deployment

## 11.1 Tenancy and data access

- Tenant from authenticated principal only.
- Transaction-local tenant context; tested under pooled connection reuse.
- Forced RLS; partition pruning with explicit parameterized tenant predicate.
- No default partition; fail-loud inserts for unprovisioned tenants.
- `rag_app`: non-superuser, non-owner, no `BYPASSRLS`, no child partition grants.
- `rag_migrator`: non-superuser schema owner, migrations only.
- Provisioning via restricted admin role/security-definer functions; superuser
  bootstrap only.
- Audit events append-only; app cannot mutate them.

## 11.2 Deployment topology

- Single-host Docker Compose behind TLS reverse proxy (Caddy/nginx), no
  Kubernetes.
- Services: API, Celery worker, Next.js, ParadeDB (pinned 0.24.1 PG16 digest),
  Redis, MinIO.
- Secrets via `.env`/Docker secrets/host secret store; not committed. MinIO
  private bucket; Redis `requirepass`; Groq key API container only.
- Only reverse proxy publishes ports 80/443; internal services not published;
  host firewall denies 5432/6379/9000.
- Application owns: RLS/policies, auth resolver, roles, provisioning logic,
  health checks, backup/restore scripts, restore validation, recovery runbook.
- Operations owns: host hardening/patching, firewall, TLS certs, secret
  distribution/rotation, backup scheduling/storage, capacity monitoring.
- No dedicated backup container in v1; ops schedules backups using repository
  scripts/runbook.

# 12. Observability & Audit

- Structured JSON logs: request id, tenant id, endpoint, key prefix, status,
  latency; `/ask`: retrieval time, rerank time, top score, rewrite flag, refusal
  gate flag, cited source IDs, first-content-token & total latency, Groq usage.
- No answer text, document content/excerpts, API keys, auth headers/cookies in
  logs. Query text off by default; `EVAL_LOG_QUERIES=false`; production startup
  rejects `true`.
- `audit_events`: provisioning, key create/revoke, document accepted/rejected/
  delete, conversation delete; tenant-isolated reads; app INSERT/SELECT only;
  trigger rejects mutation; included in backups.
- `/metrics`: request counts, latency histograms, refusal rate, ingestion status
  counts, Celery task success/failure. Labels bounded enums only; no
  tenant/request/document/key IDs.

# 13. Implementation Roadmap & Milestones

## Phase 1 — Infrastructure, schema, provisioning, auth

- Compose with pinned images; bootstrap extensions; roles; Alembic base schema;
  partitions, RLS policies; API key resolver; transaction-local tenant context;
  provisioning CLI functions; health checks.

## Phase 2 — Ingestion & extraction

- MinIO upload, Celery reliability, worker tenant resolution, parser + locators,
  prose chunking with bge tokenizer, GLiNER entities + chunk_entities,
  idempotency, attempts, deletion state machine.

## Phase 3 — Hybrid retrieval & reranking

- Partitioned HNSW and BM25 indexes; RRF SQL with explicit tenant filters;
  entity filtering in both branches; ONNX reranker singleton; warmup and
  capacity controls; exact-kNN recall harness per tenant.

## Phase 4 — Grounded generation & guardrails

- SSE `/ask`; Groq reasoning config; refusal gate; citation validation;
  calibration dataset split; held-out evaluation; metrics and structured logs.

## Phase 5 — Frontend & source access

- Next.js BFF session handling; upload/status UI; ask view; citation drawer;
  original open/download streaming; SSE proxy.

v1 milestones: basic table extraction and entity-filter UI in v1; multi-turn
with conversation API, query rewriting, message citation snapshots, and ~20
multi-turn evaluation conversations as final v1 milestone.

Explicitly out of v1: OCR, SSO/user accounts, tenant admin console, borderless
table guessing, advanced merged-cell reconstruction, spreadsheet type
inference, embedded/in-app viewer, presigned URLs.

# 14. Release Gates

1. **CI on every PR:** unit tests (metrics, citations, auth resolver,
   sanitizer); ParadeDB integration with migrations, two tenants, ingest
   fixture, query, `EXPLAIN` partition + BM25 index, cross-tenant leak zero,
   unprovisioned insert raises; audit tests (all required actions write events,
   tenant isolation, app cannot update/delete, trigger blocks mutation); logging
   tests (redaction, production rejects `EVAL_LOG_QUERIES=true`, metric series/
   labels, worker failure/retry counters, pooled connection context cleanup).
2. **Retrieval:** per-tenant exact kNN benchmark; recall@25 >= 0.90 at target
   tenant sizes before relying on iterative scan/ef_search settings.
3. **Latency:** measure retrieval+rerank p95 and first-content-token separately
   at 3 QPS on 4 vCPU; revise 150 ms/200 ms targets from measurements.
4. **Grounding:** threshold selected on calibration; held-out reports answerable
   recall, unanswerable refusal, citation validity, coverage, support; 100% of
   returned sources cited and zero invalid markers surviving; false refusals and
   false answers tracked separately.
5. **Ingestion correctness:** fixtures (text PDF, DOCX, plain text, multi-column/
   table PDF, image-only PDF, corrupt PDF); real locators/page-boundary chunks/
   token budget/384-dim embeddings/entity schema; scanned/corrupt failed with
   zero chunks; idempotency/redelivery/reprocess/delete; table Markdown,
   escaping, empty cells, header repetition, row-atomic splitting, per-page
   segmentation, oversized warning, structured locators, table separation,
   unchanged prose; normalization null-on-ambiguous.
6. **Provisioning & isolation:** atomic provisioning rollback; concurrent
   provisioning no-op; unprovisioned insert raises; revoked key rejected;
   cross-tenant read/write blocked every endpoint; RLS tested as `rag_app` and
   non-superuser owner; `pg_roles` assertions; startup health failures for
   missing partition/RLS; direct child partition read denied; `EXPLAIN` pruning
   for vector and BM25; filter-in-CTE before ranking.

# 15. Documented Limitations & Traceability

- OCR, SSO/user accounts, vendor admin console, advanced table structures,
  embedded viewer, and presigned URLs are deferred/out of v1.
- Initial 100-question grounding set is preliminary, not statistically strong.
- 150 ms retrieval+rerank and 200 ms TTFT are targets to measure and revise,
  not verified claims.
- ParadeDB 0.24.1 runtime behavior (BM25 DDL/query, partition pruning) must be
  confirmed by CI integration smoke tests on the pinned image; the original
  PRD's `create_bm25`/`en_stem`/`@@` forms are invalid at that version.
- All decisions trace to `rag-verification/DECISIONS.md`; measurements and
  refuted claims are in `rag-verification/REPORT.md`.
