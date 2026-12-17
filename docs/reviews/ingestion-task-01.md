# Review: Ingestion Task 01 — dependencies and settings

- Date: 2026-12-17
- Branch: `ingestion/task-01-deps-config`
- Spec: `specs/02-ingestion-tasks.md` Task 01, `specs/02-ingestion-plan.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass; no blocking or important findings

## Acceptance checks

- Dependency additions match Task 01 (boto3, celery[redis], redis,
  python-multipart, PyMuPDF, python-docx, FastEmbed, psycopg[binary]) with
  consistent `uv.lock`; GLiNER packages deferred to Task 02 (no circularity, no
  torch/CUDA entry).
- Settings fields/defaults match plan contract (storage, upload, chunking/
  embedding, model IDs/revisions, cache dir, worker reliability/concurrency/
  ONNX threads, delete sweeper, `minio_secure`, derived `sync_database_url`
  with percent-encoded credentials, derived `broker_url` override).
- Validators reject invalid overlap ratios (including NaN/Inf), embedding token
  limit >512/<=0, non-positive limits, blank model identifiers; production
  `EVAL_LOG_QUERIES` guard preserved; `worker_task_max_retries >= 0` accepted
  (0 legitimately disables retries).
- `.env.example` names only/safe placeholders; `.gitignore` excludes
  `backend/.cache/`; no secrets or out-of-scope files.

## Minor findings and resolutions

| Observation | Action |
| --- | --- |
| Default `model_cache_dir` was CWD-relative, so `backend` cwd would resolve `backend/backend/.cache/models` | Added `REPO_ROOT` resolution validator so relative `MODEL_CACHE_DIR` resolves against repository root; updated unit test and env comment |
| Broker URL percent-encoding untested with special characters | Added assertion with `r@dis pass+/=` password expecting RFC 3986 encoding |
| `WORKER_CONCURRENCY=2` not annotated as measured starting point | Added `.env.example` comment referencing DECISIONS §14 |
| PyMuPDF 2.x pulls heavier transitive packages | Noted for Task 02/05 compatibility check; no contract violation, dependency set unchanged |

## PR #8 review suggestions (2026-12-17)

- Changed `celery_broker_url` to `SecretStr | None = None` so override credentials are
  not exposed in settings repr/logging; `broker_url` unwraps only internally;
  tests assert secret hidden from repr.
- Added cross-field `model_validator` rejecting
  `CHUNK_TARGET_TOKENS > EMBEDDING_MAX_TOKENS`; unit test covers rejection and
  equality boundary.
- Re-ran `./scripts/check.sh`: ruff/mypy OK, **76 unit tests passed**.

## Verification evidence

- `uv --directory backend sync --frozen` -> exit 0 (93 packages checked).
- Imports of all added packages succeeded under Python 3.12.
- `./scripts/check.sh` -> ruff format/check clean, mypy 21 files OK,
  **76 unit tests passed** (after PR review suggestions).
- Evidence summary: `evidence/ingestion-task-01.md`.

## Follow-ups

- Task 02 spike must verify/pin bge and GLiNER model IDs/revisions in settings
  (current placeholders `main` are intentionally replaced there) and confirm
  PyMuPDF 2.x API compatibility for per-page parsing.
