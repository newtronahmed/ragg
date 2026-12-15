# Hybrid RAG spec: claim ledger, harness results, ranked changes

Spec reviewed: *PRD & Solution Architecture: Hybrid RAG & NLP Extraction Platform* (22 pages).
Run date: 2026-12-01. All raw outputs are in `results/*.json`; every number below comes from one of them.

## 0. Read this first

**Your inputs did not arrive** (pins, hardware, scale, corpus). I used these instead, so treat anything marked *synthetic* or *stand-in* as pattern evidence, not a prediction for your system:

| Item | What I used | Why it matters |
|---|---|---|
| Postgres | 16.15 (Ubuntu apt) | ParadeDB images may ship another major |
| pgvector | **0.8.1**, built from tag `v0.8.1` | iterative scan needs >= 0.8.0 |
| ParadeDB | **source at tag `v0.24.1` only**; no binary | BM25 SQL could not be *executed*. ParadeDB's upgrade docs call 0.24.1 "latest" while Docker Hub showed a 0.25.x extension image, so **you must pick the pin deliberately** |
| Hardware | 2 vCPU Intel Xeon @ 2.1 GHz, 7.8 GB | far below a "4 workers x 4 threads" deployment |
| Vectors | synthetic clustered unit vectors, N = 60,000, d = 384 | recall *patterns* only |
| Text | GNU/Apache licence texts (`/usr/share/common-licenses`) | real legal prose but no numbers, tables or finance; CUAD/FinanceBench not tried |
| Network | Hugging Face, Docker registries and Groq blocked | embed, rerank, TTFT, exact tokenization not run |

**Corrections to my own earlier review** (tested, not supported):
1. "`ROW_NUMBER()` in the same SELECT can defeat HNSW ordering": **not observed.** The spec's form uses the HNSW index (`a2_vector_plan.json`).
2. "`str(list)` needs an explicit `CAST`": **not needed.** The spec's SQLAlchemy+asyncpg call ran and returned rows (`a3_asyncpg_cast.json`). Passing a Python list is what fails.

**A measurement bug I caught and fixed:** my first recall run showed recall 1.000 for a 5%-selectivity tenant with iterative scan *off*. The cause was psycopg auto-preparing the statement. The generic plan cached during the exact-kNN baseline (index scans disabled) was reused for the approximate queries. Reproduced directly (rows returned: 3 before, 30 after), then reran everything with auto-prepare off. The numbers below are from the clean rerun. The same effect can occur in any app that shares one prepared statement across sessions with different planner settings.

## 1. Claim ledger

Status key: **REFUTED** = contradicted by something I ran or read at the pinned version. **PARTIAL** = some of it holds. **UNVERIFIED** = could not run; what's needed is stated. "Static" = checked against source code, not executed.

| # | Claim in the spec | Status | Evidence | Primary source |
|---|---|---|---|---|
| 1 | **FR-06** strict tenant isolation | **REFUTED as specified** | `QueryRequest.tenant_id` is a request-body field and there is no authN anywhere in the spec. Test (`e_leak.json`): caller "acme" sending `tenant_id=globex` gets **30/30 rows from globex**. Fixed design (tenant from token via `set_config(..., true)` + RLS, query with *no* tenant WHERE): **0 foreign rows**, fail-closed when unset. Hazard shown: session-level `set_config` leaked globex rows to the next pooled request | executed on PG 16.15; Postgres RLS docs (link not fetched this session) |
| 2 | BM25 scans filter on `tenant_id` "natively" | **REFUTED as specified** (static) | DDL indexes `content` only. ParadeDB documents that text-equality pushdown needs the column indexed with the `pdb.literal` tokenizer. Corrected DDL in `sql/corrected_ddl.sql`; **runtime pushdown unverified** (needs ParadeDB + `EXPLAIN`) | [Filtering](https://docs.paradedb.com/documentation/filtering) |
| 3 | HNSW traversals filter on `tenant_id` "natively" | **REFUTED** | pgvector applies the filter *after* the index scan. Measured with iterative scan off (the default): 5%-selectivity tenant returns **2.9 of 30 rows**, recall 0.096; 50% tenant returns 21.1, recall 0.68 (`b_hnsw_recall.json`, random layout, ef_search 40) | [pgvector v0.8.1 README, "Iterative Index Scans"](https://github.com/pgvector/pgvector/tree/v0.8.1#iterative-index-scans) |
| 4 | `SET hnsw.iterative_scan='relaxed_order'` makes filtered HNSW find the top-K | **PARTIAL** | Fixes the row count (30/30) but not recall: 0.83 at 5% selectivity; when HNSW is used for small tenants, 0.87 at 0.5% and **0.40 (11.9/30 rows) at 0.05%**, 40-60 ms. `ef_search=100` did not help. `strict_order` is worse (0.70 / 0.70 / 0.39). Spec gives no mechanism to apply it per connection (it is session-scoped). Needs pgvector >= 0.8.0 | same README; `b_hnsw_recall.json` |
| 5 | BM25 DDL `CALL pg_search.create_bm25(...)` with `en_stem` | **REFUTED** (static; runtime inconclusive) | At tag `v0.24.1`: extension schema is `paradedb` (control file); no `create_bm25` function exists in `pg_search/src`; `en_stem` is not in the tokenizer registry (`tokenizers/src/manager.rs`); the `text_fields` literal is not valid JSON (unquoted keys). Documented form is `CREATE INDEX ... USING bm25 (...) WITH (key_field='id')`. Runtime run failed (`pg_search` unavailable here), so that failure is environmental | [Create an index](https://docs.paradedb.com/documentation/indexing/create-index.md); [source @ v0.24.1](https://github.com/paradedb/paradedb/tree/v0.24.1) |
| 6 | BM25 query `OPERATOR(pg_search.@@)` ... `ORDER BY score` | **REFUTED** (static) | Operators defined at the tag: `@@@`, `\|\|\|`, `&&&`, `===`, `###`; there is no `@@`. Score is `pdb.score(id)`, not a column | [Score](https://www.paradedb.com/docs/reference/full-text/score.md); `pg_search/src/api/operator.rs` |
| 7 | 250-350-word chunks fit the reranker's 512 tokens | **UNVERIFIED** | Lower bound only: tokens/word >= 1.20; at 350 words the p95 lower bound is 489 before adding the query, and 4.7% of chunks *certainly* exceed 512 with a ~20-token query. Exact rates need the real tokenizer | [ONNX dir lists `model_quantized.onnx`](https://huggingface.co/Xenova/ms-marco-MiniLM-L-6-v2/tree/main/onnx) |
| 8 | The embedder encodes each 250-350-word chunk | **REFUTED at the model-card default** | Card: input over **256 word pieces is truncated**; trained at **128**. Lower bound p50 is 291 tokens even at 250 words, so **100% of chunks at 250, 300 and 350 words are certainly truncated** at 256 (`c_tokenize.json`, licence-text stand-in). Caveat: FastEmbed's own limit is unverified | [all-MiniLM-L6-v2 card](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) |
| 9 | Retrieval + rerank < 150 ms p95 | **UNVERIFIED** | Only the vector half of retrieval ran: p95 8.8 / 16.6 / 36.0 ms at concurrency 1 / 4 / 8 on 2 vCPU, 60k rows. Embed, BM25, rerank not run | `d_bench.json` |
| 10 | LLM TTFT < 200 ms with SSE streaming | **UNVERIFIED; not implemented** | Reference controller has no `stream=True`; `/ask` returns a complete `QueryResponse`. Latency unmeasured (needs `GROQ_API_KEY`) | spec, "FastAPI Retrieval & Grounded Generation Controller" |
| 11 | `gpt-oss-20b`, `temperature=0`, `max_tokens=1024` yields the answer text | **UNVERIFIED** | Groq docs: gpt-oss supports `reasoning_effort` (low/medium/high), uses `max_completion_tokens`, and returns reasoning in a separate field. Spec sets none of these. Whether content can come back empty needs a live call (`d_bench.py` groq stage counts empty responses) | [Groq reasoning docs](https://console.groq.com/docs/reasoning) |
| 12 | Refusal below score 0.35 | **REFUTED as implemented** | Controller only refuses when SQL returns zero rows; no threshold check exists. The reranker applies a sigmoid, so 0.35 is on the sigmoid scale. Calibration needs labelled answerable and unanswerable queries (`f_ablation.py`, not run) | spec, controller + "Prompt Refusal Guards" |
| 13 | Every assertion maps to a valid `[Source X]` ("near-zero hallucination") | **UNVERIFIED; no check exists** | Controller returns all 5 sources whether or not they were cited and never parses the answer. `citations.py` adds the missing check (tests pass). Faithfulness itself needs an LLM run plus labels | spec, controller (Steps 4-5) |
| 14 | Single-transaction atomic ingestion; async Celery scale-out | **UNVERIFIED** | Spec has no `acks_late`, idempotency or `documents` table. Celery documents Redis redelivery of unacknowledged tasks after `visibility_timeout`. Kill-a-worker test needs Docker | [Celery Redis docs](https://docs.celeryq.dev/en/v5.0.0/getting-started/brokers/redis.html) |
| 15 | The vector CTE runs as written (asyncpg binding, window form) | **VERIFIED (vector half)** | Ran via SQLAlchemy+asyncpg with `str(list)`; plan uses the HNSW index for tenants of 5% and above and the tenant btree for tenants of 0.5% and below at N = 60k. Planner choice depends on table size, so don't assume it holds at scale | `a2`, `a3` JSON |

## 2. What ran vs what did not

| Item | Ran? | Notes |
|---|---|---|
| (a) verbatim DDL + RRF | Partly | vector parts ran; BM25 parts failed for environmental reasons; static checks against `v0.24.1` source ran. **Corrected BM25 DDL/query + `EXPLAIN` pushdown check: not run** (`sql/corrected_*.sql` ready) |
| (b) HNSW recall | **Yes** | synthetic vectors, 2 tenant layouts, 4 tenant sizes, 6 settings, 2 index configs |
| (c) tokenization | Bound only | exact mode needs Hugging Face access |
| (d) benchmark | Retrieve (vector half) only | embed/rerank/Groq need your hardware, models and key |
| (e) leak test | **Yes** (vector half) | BM25 half needs ParadeDB |
| Step 3 ablation + threshold | **No** | needs ParadeDB, models and a labelled set; metrics, RRF and threshold code unit-tested (10 tests pass, which verifies the code, not the spec) |

## 3. Spec changes ranked by measured impact (max 5)

1. **Take `tenant_id` from the validated token and enforce RLS with `SET LOCAL`.** Measured: forged id returned 30/30 foreign rows; RLS design returned 0 and failed closed. Never use session-level settings on pooled connections.
2. **Re-derive the chunk budget in tokens from the embedder's real limit.** Measured lower bound: 100% truncation at every size. Chunk with the model's own tokenizer, or switch to a longer-context embedder. Re-run `c_tokenize.py` in exact mode first.
3. **Stop relying on one session GUC for filtered vector search.** Measured: 2.9/30 rows without it, recall 0.40 at the smallest tenant even with it. pgvector's own README suggests partial indexes (few tenants) or list partitioning (many); decide with your tenant count, then re-run `b_hnsw_recall.py` at your scale.
4. **Replace the BM25 DDL and query with the documented API at your pinned version**, with `tenant_id` indexed as `pdb.literal`. Static evidence is strong; confirm with `EXPLAIN` on a real ParadeDB.
5. **Implement the two missing guardrails, then calibrate them:** a threshold refusal and citation verification (`citations.py`). Set the threshold from a held-out split with `f_ablation.py`, reported on both logit and sigmoid scales.

## 4. To finish the unverified items

- ParadeDB image tag (and its pgvector version) plus Docker access: items 2, 5, 6, 14, the BM25 half of (a)/(e), and Step 3.
- A corpus: your documents in `CORPUS_DIR`, or a public set converted to `data/corpus.jsonl` and `data/queries.jsonl` (format in `f_ablation.py`), including unanswerable queries for the threshold.
- Hugging Face access: items 7 and 8 exactly. `fastembed` and the reranker directory: item 9.
- `GROQ_API_KEY`, run from the region you will deploy in: items 10 and 11.
- Your scale (tenants, chunks per tenant, QPS) and core count: items 3, 4 and 9 only mean something at your scale.

Run order is in `run_all.sh`; `compose.yaml` pins images from your two variables.
