# Hybrid RAG platform — decision record

Date: 2026-12-15
Status: Grilling complete; amended per reviewer feedback.

This record is the result of a 22-question design grilling of
`PRD & Solution Architecture_ Hybrid RAG & NLP Extraction Platform.pdf`.
Where this record conflicts with the PRD, this record wins.
`rag-verification/REPORT.md` remains the measured evidence baseline
(claim ledger and harness results).

Each decision is expected to map to code, a test, an operational procedure,
or an explicitly documented limitation.

---

## 1. Target and baseline

- Working target: 20 tenants (skewed: one or two large, long tail of small),
  ~1M chunks total, 3 QPS peak.
- Hardware budget: 4 vCPU for API + ONNX inference, 2 vCPU for the Celery worker.
- Verified issues from `REPORT.md` are accepted as settled:
  tenant leak, filtered-HNSW recall loss, MiniLM embedding truncation,
  invalid BM25 DDL/query, Groq parameter gaps, and missing refusal/citation
  guardrails.

---

## 2. Tenancy, authentication, isolation, and roles

### 2.1 Authentication and tenant context

- `tenant_id` comes only from an authenticated principal, never from a
  request body.
- Per-tenant API keys for v1, stored in `api_keys` as SHA-256 hashes with
  `tenant_id`, `revoked_at`, and last-used metadata.
- API key resolution sits behind a small `AuthPrincipal` resolver interface
  so JWT verification can replace it later without changing retrieval, RLS,
  or tenant-isolation logic.
- Every request transaction sets context with
  `SELECT set_config('app.tenant_id', $tenant_id, true)`. The `true` makes it
  transaction-local; the setting disappears on commit or rollback.
- Connection-pool reuse must be tested: after commit/rollback, no tenant
  context remains on the pooled connection.
- RLS is enabled and `FORCE`d on tenant-scoped tables.

### 2.2 Database roles

- **`rag_app`** — runtime connection for API and worker only.
  Non-superuser, non-owner, no `BYPASSRLS`. Tenant-scoped RLS applies.
  Has only the grants its work needs.
- **`rag_migrator`** — schema owner used only by Alembic.
  Non-superuser, no `BYPASSRLS`. Forced RLS applies if it queries rows.
  Never serves application traffic. It is a member of `rag_provision_owner`
  (bootstrap) so it can still run migrations after migration 0002 transfers
  ownership of `document_chunks` and `chunk_entities` to that role.
- **`rag_provisioner`** — login role used only by the admin CLI.
  It has no direct table rights. It has `EXECUTE` on the
  `SECURITY DEFINER` functions owned by the non-login `rag_provision_owner`
  role: `provision_tenant(uuid)`, `deprovision_tenant(uuid)`, and
  `list_tenants_for_invariants()` (the last also granted to `rag_app` for
  health invariant checks, returning only active tenant IDs).
  Those functions perform the UUID-derived partition + auto-attached BM25 and
  HNSW index creation, tenant row insert, first-key mint, and decommission in
  one transaction. Audit events are written for each operation.
- **`rag_provision_owner`** — non-login owner of the provisioning/invariant
  functions and, from migration 0002, of `document_chunks` and `chunk_entities`
  because PostgreSQL partition `CREATE PARTITION OF` / `DETACH PARTITION`
  requires parent table ownership (no grantable ALTER privilege exists).
  It has schema CREATE/USAGE and DML grants on `tenants`/`api_keys`/
  `audit_events`; FORCE RLS still applies and functions set transaction-local
  `app.tenant_id`.
- Superuser is reserved for initial cluster bootstrap only: creating roles,
  the database, and extensions such as `vector` and `pg_search`.
  Superuser is never used by the API, worker, or routine provisioning.
- Gate 6 asserts:
  - `rag_app` lacks `SUPERUSER` and `BYPASSRLS` via `pg_roles`.
  - `rag_app` cannot run provisioning SQL or create partitions.
  - The startup health check refuses healthy if the connected role is
    superuser or has `BYPASSRLS`.
  - RLS tests run as `rag_app` and as the non-superuser owner.

### 2.3 Partitioning and provisioning

- `document_chunks` is `LIST` partitioned by `tenant_id`, one partition per
  tenant. Partition names are derived deterministically from the tenant UUID
  (never from user-supplied strings).
- One HNSW index per partition and one attached child BM25 index per partition.
  BM25 is declared once on the partitioned parent using ParadeDB's documented
  `USING bm25` DDL; observed ParadeDB 0.24.1 behavior (spike 2026-12-15) is
  that the parent declaration automatically creates/attaches child BM25 indexes
  for existing and future partitions, and manually creating a second child BM25
  index errors (`a relation may only have one USING bm25 index`).
- No default partition. An insert for an unprovisioned tenant must fail loudly.
- Provisioning is one atomic admin transaction: insert tenant, create
  partition, create its HNSW index (BM25 child index comes from the parent
  declaration), mint the first API key. A forced failure partway leaves nothing
  partial. Concurrent provisioning for the same tenant is a no-op.
- Decommissioning drops the partition, marks `tenants.deprovisioned_at`, and
  revokes keys; audit history remains; re-provisioning a deprovisioned tenant
  fails loudly.
- Startup health check verifies every tenant in `tenants` has a matching
  partition and that RLS is enabled/forced.
- `rag_app` gets no privileges on child partitions directly; it accesses only
  the parent table. Provisioning also enables/forces the identical RLS policy
  on each partition. Gate 6 attempts a direct partition read as `rag_app` and
  expects permission denied.

---

## 3. Retrieval and search

- Hybrid search remains vector + BM25 fused by Reciprocal Rank Fusion with
  `k = 60`, then reranked to the top 5 sources.
- Iterative scan (`SET hnsw.iterative_scan = 'relaxed_order'`) is retained
  only as an optional safety net, not as the mechanism recall depends on.
- Queries include an explicit parameterized `tenant_id` from the authenticated
  principal, which enables partition pruning.
- Exact-search benchmarks per partitioned tenant are required to measure
  actual recall before removing iterative scan from the critical path or
  fixing `ef_search`.
- ParadeDB is pinned to **0.24.1 for PostgreSQL 16 by digest** (recorded in
  `compose.yaml`), not a floating tag.
- BM25 uses that version's documented `USING bm25` DDL once on the partitioned
  parent, which auto-attaches child BM25 indexes per partition. Operators
  `@@@` and `|||` both tested with `pdb.score(id)` against parent queries; the
  invalid `CALL pg_search.create_bm25` and `en_stem`/`@@` forms from the PRD
  are not used.
- A CI smoke test creates the schema, inserts rows for two tenants, and
  asserts via `EXPLAIN` that the parent BM25 query touches only the target
  partition and uses the attached child BM25 index.
- Embedder: `bge-small-en-v1.5` (384 dimensions, 512-token window).
  The `vector(384)` schema and HNSW index remain valid.
- Chunk budget: approximately 400 tokens with ~15% overlap, measured with the
  bge tokenizer.
- Prose chunks are split at page boundaries before chunking so no prose chunk
  spans two pages.
- Reranker: INT8 ONNX MiniLM cross-encoder with a 512-token pair budget that
  accounts for the query; top 5 candidates are sent to generation.

---

## 4. Parsing, locators, and tables

### 4.1 Parsing

- PDFs: PyMuPDF, per page.
- DOCX: `python-docx`.
- Plain text: one document.
- A citation must identify the source location the parser actually observed.
  Never manufacture a page number to satisfy the schema.
- `page_number` is nullable. PDF chunks carry the observed page number;
  DOCX carries paragraph-range locations in a structured `locator`;
  plain text uses a paragraph-range/section locator.
- Scanned/no-extractable-text PDFs are marked `failed` with reason
  "no extractable text"; they produce zero chunks.
- OCR is deferred/out of v1.

### 4.2 Basic tables (v1 milestone)

- Parsing: PyMuPDF `find_tables()` for PDFs and `python-docx` table objects for
  DOCX. No OCR, no borderless-table guessing, no advanced merged-cell
  reconstruction, no spreadsheet-style type inference.
- Cell values are preserved as plain strings. Do not normalize numbers,
  currencies, dates, or percentages; preserve original text and meaning.
- Tables serialize as Markdown with the header row. Markdown characters are
  escaped and empty cells rendered consistently so serialization cannot corrupt
  table structure.
- Rows stay atomic. Split only between rows, repeating headers at the top of
  every continuation chunk. Table chunks are never merged with surrounding
  prose.
- PDF tables are page-scoped. A multi-page table becomes separate page-level
  segments retaining the `table_index`.
- Structured locators:
  - PDF: `{ "type": "table", "table_index": n, "page": p }`
  - DOCX: `{ "type": "table", "table_index": n }`
- Original untruncated table row is retained in stored `content` where
  possible. If a row exceeds the embedding model's 512-token ceiling, truncate
  only the embedding input (`embedding_text`) and log a warning.
- Gate 5 verifies: Markdown serialization, Markdown special-character escaping,
  empty cells, header repetition, row-atomic splitting, per-page segmentation,
  oversized-row warnings, structured table locators, separation between
  different tables, and unchanged prose extraction.

---

## 5. Chunk representations and generation context budget

Chunks carry two distinct stored representations:

- **`content`** — complete parser-observed chunk text, including the full
  untruncated table row. This is the canonical stored source representation.
- **`embedding_text`** — the bounded text actually sent to `bge-small-en-v1.5`,
  truncated at its 512-token ceiling when necessary, with a warning logged.
  The embedding vector is computed from this column.

The generation prompt builder has its own budget, independent of the embedder:

- Each source chunk is capped at 400 tokens using the generation model's
  tokenizer.
- The five-source context block is capped at 2,000 tokens.
- Truncation is marked and logged.
- The citation drawer excerpt is exactly the text passed to the model.
- Full chunk text remains in `content` and in the original file.

---

## 6. Ingestion pipeline

### 6.1 Data model

- `documents`: `id`, `tenant_id`, `document_name`, `content_sha256`, `status`
  (`pending | processing | indexed | failed | deleting`), `error`,
  `created_at`, active attempt/version metadata, deletion error.
- Unique constraint on `(tenant_id, content_sha256)` so uploading identical
  bytes returns the existing document instead of duplicating work.
- `document_attempts`: `id`, `document_id`, `status`
  (`pending | processing | failed | succeeded`), `error`, timestamps.
  Tracks reprocessing attempts separately from the current indexed version.
- `chunk_entities`: `chunk_id`, `tenant_id`, `type`, `raw_text`,
  `normalized JSONB` nullable, `start_offset`, `end_offset`.
- `audit_events`: append-only audit records (see Section 13).

### 6.2 Celery reliability

- `acks_late=True`, `task_reject_on_worker_lost=True`, explicit visibility
  timeout, bounded retries; after exhaustion mark the attempt failed.
- Task payload carries only `document_id` and `attempt_id`; never a trusted
  `tenant_id`.
- Worker resolves the tenant through a narrowly scoped `SECURITY DEFINER`
  lookup, sets transaction-local tenant context from that result, and re-reads
  the document under RLS before acting. It refuses if status is `deleting` or
  the document no longer exists.

### 6.3 Transaction boundary and idempotency

All costly work — fetching bytes from MinIO, parsing, table extraction,
chunking, GLiNER extraction, normalization, and embedding — happens outside
any database transaction.

The final transaction only:

1. Deletes the prior chunks and `chunk_entities` for the document.
2. Inserts the replacement chunks, embeddings, entities, and table rows.
3. Updates `documents.status = 'indexed'`, active attempt/version, and clears
   error.

Because PostgreSQL MVCC holds the old rows until commit, a failed transaction
rolls back to the previous indexed state intact.

- First ingestion: `pending → processing → indexed` or `failed` with zero
  usable chunks.
- Reprocessing an existing document: old chunks remain searchable while the
  new attempt runs. A failed replacement records the attempt as failed and
  leaves the document `indexed` on the old version.
- A redelivered/retried task replaces chunks for the document rather than
  appending, because the write transaction deletes prior rows first and runs
  in one transaction.

### 6.4 Deletion state machine

Deletion is retryable and does not assume a distributed transaction across
PostgreSQL and MinIO:

1. `DELETE /documents/{id}` opens a transaction, sets
   `documents.status = 'deleting'`, and deletes the document's chunks/entities
   immediately so it disappears from retrieval. Commit. Return `202` with
   deletion status.
2. Enqueue `purge_document(document_id)` after commit. A periodic sweeper
   re-enqueues any `deleting` document whose cleanup is stale, covering the
   crash-between-commit-and-enqueue case.
3. Worker deletes the MinIO object, treating "object not found" as success;
   then deletes the `documents` row (or marks it retained if the retention
   model requires it).
4. Failures stay `deleting` with `delete_error` and retry with backoff.
   `GET /documents` exposes deletion status.
   `GET /documents/{id}/content` returns `410` while deleting.
5. Retry is safe in both partial-failure orderings: missing object + existing
   row, and missing row + existing object.

---

## 7. Entity extraction and filtering

- GLiNER only; BERT is dropped.
- Fixed schema for v1: organizations, dates, monetary values, and domain
  reference IDs (contract numbers, SKUs).
- `chunk_entities` is written in the same ingestion transaction as chunks.
  `raw_text` is always preserved.
- Deterministic normalization only:
  - Dates to ISO strings where unambiguous.
  - Monetary values to `{amount, currency}` only when a currency symbol/code
    is explicit.
  - `normalized` is null when ambiguous; never guess.
- Indexes: `(tenant_id, type)` plus GIN on `normalized`.
- Consumers:
  - Citation drawer entity chips.
  - Optional entity filter pushed into **both** vector and BM25 branches
    before ranking (post-filtering would reintroduce recall collapse).
- Filter UI: type dropdown; value/range input only for types with normalized
  values; raw-text substring match otherwise. Filter is empty by default.
- If no consumer materializes beyond the drawer, extraction can be demoted to
  an on-demand endpoint; the schema stays.
- Gate 5 tests extraction/normalization (ambiguous stays null). Gates 4 and 6
  test filter-in-CTE before ranking and tenant-scoped filter behavior.

---

## 8. Generation, citations, and guardrails

### 8.1 Streaming contract

- `/ask` is an SSE endpoint (`text/event-stream`) with event grammar:
  - `sources` — validated citation metadata emitted immediately after rerank,
    before the LLM starts.
  - `token` — answer deltas only.
  - `done` — usage, final cited sources, conversation/message IDs where
    applicable.
- Groq call uses `openai/gpt-oss-20b` with `stream=True`,
  `reasoning_effort="low"`, and explicit `max_completion_tokens`
  (not `max_tokens`).
- Reasoning tokens are captured separately and never forwarded to the client.
- Measure and report two separate numbers: first-content-token latency and
  full-answer latency. The 200 ms TTFT SLA is renegotiated from measured
  values on target hardware.

### 8.2 Refusal and citation validation

- **Pre-generation gate:** after reranking, if the top score (sigmoid scale,
  provisional threshold 0.35 pending calibration) is below threshold, skip
  Groq entirely and return the refusal string. Log the top score with every
  query to build a distribution from real traffic.
- **Post-generation validation:**
  - Parse `[Source N]` markers against the 5 reranked chunks.
  - Return in `done` only the sources actually cited; keep original rerank IDs
    (no renumbering of streamed text).
  - An answer with no valid citation is replaced by the refusal string.
  - An out-of-range marker is stripped, logged as a metric, and the remaining
    answer is returned.
- Refusals show no citations.

### 8.3 Citation metrics vs grounding metrics

Gate 4 distinguishes:

- **Citation validity** (deterministic, gate-enforced): every `[Source N]`
  refers to an eligible source; every returned source is actually cited; zero
  invalid markers survive post-processing.
- **Citation coverage** (evaluation): proportion of factual claims carrying a
  citation.
- **Citation support / faithfulness** (evaluation): whether the cited source
  actually entails the claim, via human labels or a separately validated
  evaluator.

The product does not claim "near-zero hallucination" from valid citation IDs
alone; grounding quality is reported from held-out evaluation.

### 8.4 Calibration dataset

- Initial labelled set: 100 questions split into stratified calibration and
  held-out sets:
  - Calibration: 60 questions (30 answerable, 30 unanswerable).
  - Held-out: 40 questions (20 answerable, 20 unanswerable).
- Drawn across representative document types and tenant distributions.
- Threshold is selected only on calibration; Gate 4 reports on held-out.
- Track **false refusals** (answerable refused) and **false answers**
  (unanswerable answered) separately.
- The 100-question baseline is preliminary, not statistically strong.
  Grow the set from labelled examples collected with consent, not scraped
  production logs.

---

## 9. Citation drawer and original file actions

### 9.1 Citation drawer

- On `sources`, the drawer knows the up-to-5 eligible sources and shows them
  in a pending/neutral state.
- As `[Source N]` markers appear in the streaming answer, that source becomes
  marked as cited and clickable.
- On `done`, uncited sources disappear; only cited ones are listed, keeping
  original rerank IDs, ordered by first citation in the answer.
- Answer text is never modified after streaming.
- Entry content: source label, document name, real locator (PDF page, DOCX
  paragraph range, table locator), the exact chunk excerpt passed to the model,
  and entity chips from GLiNER JSONB.
- Clicking an inline `[Source N]` opens the drawer at that entry and highlights
  it. Clicking a drawer entry highlights matching inline markers and scrolls to
  the first one.
- Multi-turn citations are stored and rendered per assistant message.
- Mobile: bottom sheet, same behavior.
- Out of v1: an embedded PDF/DOCX viewer or in-app original-file preview.

### 9.2 Original file actions

- Serving path: authenticated
  `GET /documents/{id}/content?disposition=inline|attachment`.
  Resolves tenant from API key, verifies `documents` row belongs to tenant, and
  streams bytes from MinIO through the API. No direct MinIO access, no
  presigned URLs in v1.
- Headers: `X-Content-Type-Options: nosniff`; content type from stored document
  kind (`application/pdf` or `text/plain` only for inline; DOCX always
  `attachment`); `Content-Disposition` with RFC 5987-encoded sanitized
  filename.
- Open original: PDFs open inline in a new tab with `#page=<page_number>`
  appended only when the citation has a real page number. DOCX/text open only
  where the browser supports it, otherwise disabled/fallback to download.
- Download: same endpoint with `disposition=attachment`, filename from
  `documents.document_name`.
- Browser never sees the API key: all requests go through the same-origin
  Next.js server proxy.

---

## 10. API key handling and browser security

- API key is submitted over HTTPS to a Next.js server route.
- Server verifies the key (e.g. via a small `/me` or existing health check) and
  stores it in a server-side session.
- Browser receives only an `HttpOnly`, `Secure`, `SameSite=Strict` cookie.
- All document upload, list, delete, original-file open/download, and `/ask`
  SSE requests go through Next.js route handlers that attach the
  `Authorization` header server-side.
- Client JavaScript never sees the key; nothing stored in `localStorage` or
  `sessionStorage`.
- Logout clears the session and cookie.
- When SSO/JWT lands later, the same session boundary stays and only the auth
  resolver changes.

---

## 11. v1 product surface and delivery milestones

### 11.1 Endpoints

- `POST /documents` — multipart upload; returns document id and status.
- `GET /documents` — tenant's documents and statuses (including deletion state).
- `DELETE /documents/{id}` — starts retryable deletion; returns 202.
- `POST /ask` — SSE; single question, or multi-turn when conversation_id is
  provided (multi-turn milestone).
- `GET /health`
- `GET /metrics` — Prometheus format, internal network only.
- `GET /documents/{id}/content?disposition=inline|attachment`
- Tenant provisioning is an admin CLI/script, not an HTTP endpoint.

Conversation API (added with the multi-turn milestone):

| Endpoint | Purpose |
|---|---|
| `POST /conversations` | Create an empty tenant-owned conversation |
| `GET /conversations` | List tenant-owned conversations, newest activity first |
| `GET /conversations/{id}` | Conversation metadata plus messages and citation snapshots |
| `DELETE /conversations/{id}` | Delete conversation and cascade messages |
| `POST /ask` | Body `{query, conversation_id?}`; omitted `conversation_id` creates a new conversation; unknown/foreign `conversation_id` returns 404 |

The `done` SSE event carries `conversation_id`, user message ID, and assistant
message ID.

### 11.2 UI

Minimal Next.js app:

- API-key entry (server-side session handling above).
- Upload view with per-document status (including failed and why).
- Single-question / multi-turn ask view consuming SSE.
- Citation drawer with original-file open/download actions.
- No tenant admin web console, no user account management, no in-app viewer.

### 11.3 Scope and milestones

- v1 launch-blocking milestones: basic table extraction and entity-filter UI.
- Final v1 milestone: multi-turn chat.
- Deferred/out of v1: OCR, SSO/user accounts, tenant admin console, borderless
  table guessing, advanced merged-cell reconstruction, spreadsheet-style type
  inference, embedded document viewer, presigned URLs.

### 11.4 Multi-turn behavior

- `conversations` (`id`, `tenant_id`, `created_at`, ...) and `messages`
  (`id`, `conversation_id`, `role`, `content`, `citations JSONB`,
  `created_at`), both tenant-scoped under RLS.
- Each assistant message stores a snapshot of citations actually used (label,
  document name, locator, excerpt) rather than joining live to
  `document_chunks`. After deletion, the entry stays visible with
  "document deleted" and open/download actions disabled.
- Query rewriting: before hybrid search, condense the last turns + current
  message into a standalone retrieval query using Groq with
  `reasoning_effort="low"` and a tight prompt. If rewriting fails or times out,
  fall back to the raw user message rather than failing the request.
- The reranker and threshold gate evaluate the rewritten query; generation
  receives recent turns plus top-5 sources.
- Context window for rewrite/generation: last 6 messages (3 exchanges).
  Older turns remain visible in UI but are not sent.
- Conversation delete removes its messages via cascade; conversation list and
  history are tenant-scoped.
- Evaluation adds ~20 multi-turn conversations covering follow-up resolution
  (unretrievable alone but answerable with history), citation persistence, and
  deleted-document citation.

---

## 12. Deployment and operations

- Single-host Docker Compose behind a TLS-terminating reverse proxy
  (Caddy/nginx). No Kubernetes.
- Secrets: no credentials in committed compose. Postgres/MinIO passwords, Redis
  auth, and `GROQ_API_KEY` come from `.env`/Docker secrets/host secret store,
  kept out of version control. MinIO bucket private; Redis `requirepass`;
  Groq key only on the API container, not the worker.
- Network exposure: only reverse proxy publishes ports (80/443). ParadeDB,
  Redis, MinIO, API, worker, Next.js stay on internal Docker network. MinIO
  console (9001) not published in production. Host firewall denies inbound
  5432/6379/9000.
- Application responsibility (in repo, gated by CI):
  - RLS policies and forced enforcement.
  - Tenant context via transaction-local `set_config`.
  - Auth resolver interface.
  - Least-privilege roles (`rag_app`, `rag_migrator`, `rag_provisioner`).
  - Partition + HNSW/BM25 provisioning logic.
  - Health checks that verify role and partition invariants.
  - Backup/restore scripts, restore validation, and recovery runbook.
  - No secrets in committed compose.
- Operations responsibility (documented, deployer-run):
  - Host hardening and patching.
  - Firewall rules and only-proxy exposure.
  - TLS certificate issuance/renewal.
  - Supplying and rotating credentials via host secret store.
  - Scheduling and storing off-host backups.
  - Monitoring host capacity.
- Backups: ops-owned backup scheduling, no dedicated backup container in v1.
  Repository retains `pg_dump`/MinIO snapshot scripts, restore validation, and
  recovery runbook. Backups include `audit_events`; documented retention.

---

## 13. Observability and audit

### 13.1 Structured logs

Application stdout structured JSON: request ID, tenant ID, endpoint, auth
principal's key prefix, status, latency; for `/ask`: retrieval time, rerank
time, top rerank score, rewritten-query flag, refusal-gate fired or not, cited
source IDs, first-content-token and total-answer latency, Groq usage.

Safety rules:

- Query text logging off by default.
- `EVAL_LOG_QUERIES=false` by default; accepts only `true`/`false`.
  Startup rejects `EVAL_LOG_QUERIES=true` when `ENV=production`.
- Structured logs never include generated answer text, document content or
  excerpts, API keys, authorization headers, or cookies.
- No raw document text in logs.

### 13.2 Audit table

- `audit_events` (`id`, `tenant_id`, `actor_key_id`, `action`,
  `target_type`, `target_id`, `metadata JSONB`, `created_at`), append-only.
- Records provisioning, API key creation/revocation, document
  upload/accepted/rejected, delete, conversation delete.
- Written in same transaction as the action where feasible.
- `rag_app` has `INSERT` and tenant-scoped `SELECT` only; `UPDATE`, `DELETE`,
  `TRUNCATE` revoked from `rag_app` and `PUBLIC`; a trigger rejects any
  mutation as defense.
- Retained per documented period (e.g., 1 year) and included in backups.

### 13.3 Metrics

- `/metrics` on the API in Prometheus format, internal network only.
- Series: request counts, latency histograms, refusal rate, ingestion status
  counts, worker task success/failure.
- Labels are bounded enums only (endpoint, method, status class, outcome,
  model). Never `tenant_id`, request IDs, document IDs, API key IDs, or query
  text.

---

## 14. ONNX capacity and concurrency

- API starts with 2 Uvicorn workers, each with its own warmed ONNX sessions,
  `intra_op_num_threads=2` per session, `inter_op=1`, and a per-process
  semaphore limiting concurrent embedding/reranking work with a bounded thread
  executor.
- Worker starts with Celery concurrency 2 and per-task
  `intra_op_num_threads=1`.
- These are starting values validated by the latency and ingestion benchmarks
  on the 4 vCPU / 2 vCPU budget and tuned from measurements.

---

## 15. Release gates (six)

1. **CI on every PR**
   - Unit tests: metrics, citations, auth resolver, sanitizer.
   - Integration suite against pinned ParadeDB:
     migrations, provision two tenants, ingest fixture, answer query,
     `EXPLAIN` asserts partition pruning + BM25 index use, cross-tenant leak
     test returns zero, unprovisioned-tenant insert raises.
   - Audit tests:
     - Audit event written for every required action.
     - Audit reads are tenant-isolated.
     - `rag_app` cannot `UPDATE`/`DELETE` `audit_events` (privilege check plus
       mutation attempt failure).
   - Logging/metrics tests:
     - Structured log redaction (no answer text, document content, API keys,
       authorization headers).
     - Production startup rejects `EVAL_LOG_QUERIES=true`.
     - `/metrics` exposes expected series and no high-cardinality labels.
     - Worker failures/retries increment task metrics.
   - Connection-pool reuse test: transaction-local `set_config` leaves no
     tenant context on next request.

2. **Retrieval gate**
   - Run `b_hnsw_recall.py` against exact kNN per partitioned tenant.
   - Require recall@25 >= 0.90 at target tenant sizes before removing
     iterative scan from critical path or setting `ef_search`.

3. **Latency gate**
   - Measure retrieval+rerank p95 and first-content-token separately at 3 QPS
     on target 4 vCPU hardware.
   - Report measured values; revise 150 ms / 200 ms targets if needed.

4. **Grounding gate**
   - Calibration split selects threshold; held-out split reports answerable
     recall, unanswerable refusal rate, citation validity, coverage, and
     support.
   - Require 100% of returned sources cited and zero invalid markers surviving.
   - Track false refusals and false answers separately.
   - No "near-zero hallucination" claim from validity alone.

5. **Ingestion correctness gate**
   - Fixtures: text PDF, DOCX, plain text, multi-column/table PDF, image-only
     PDF, corrupt PDF.
   - Assert real observed page numbers/locators, page-boundary chunking, token
     budget with bge tokenizer, 384-dim non-zero embeddings, valid entity
     JSONB, scanned/corrupt -> `failed` with zero chunks.
   - Assert idempotent re-upload returns same document, worker-redelivery yields
     single chunk set, replace-on-reprocess, delete removes object and chunks.
   - Table assertions: Markdown serialization, escaping, empty cells, header
     repetition, row-atomic splitting, per-page segmentation, oversized-row
     warnings, structured locators, separation between different tables,
     unchanged prose extraction.
   - Entity normalization tests: deterministic dates/money, ambiguous stays
     null.

6. **Tenant provisioning and isolation gate**
   - Atomic provisioning rollback leaves nothing partial.
   - Concurrent provisioning no-op.
   - Unprovisioned insert raises.
   - Revoked key rejected.
   - Cross-tenant read/write blocked on every endpoint including ingestion.
   - RLS verified as `rag_app` and non-superuser owner; role assertions via
     `pg_roles`; health check catches missing partition/RLS.
   - `rag_app` cannot directly read child partitions.
   - `EXPLAIN` shows partition pruning for vector and BM25 per tenant.
   - Filter-in-CTE before ranking and tenant-scoped filter behavior.

---

## 16. Decision to evidence mapping

Each decision above is expected to land as one of:

- **Code**: migrations, provisioning functions, auth resolver, API endpoints,
  worker tasks, frontend proxy/drawer.
- **Test**: Gates 1-6 and per-feature tests.
- **Operational procedure**: backups, restore validation, secret handling,
  TLS/firewall, capacity monitoring.
- **Documented limitation**: OCR deferred, no in-app viewer, 100-question
  baseline preliminary, 150 ms/200 ms SLAs subject to measurement.

Implementation must not turn these decisions into assumptions; if a gate fails
or a measurement contradicts a number, update this record with the measured
value and the reason.
