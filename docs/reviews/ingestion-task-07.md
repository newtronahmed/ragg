# Review: Ingestion Task 07 — bge embedding wrapper and tokenizer adapter

- Date: 2026-12-18
- Branch: `ingestion/task-07-embedding`
- Spec: `specs/02-ingestion-tasks.md` Task 07, `specs/02-ingestion-plan.md`,
  `specs/02-ingestion-slice.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass; no blocking or important findings

## Acceptance checks

- Wrapper lazily and thread-safely loads the pinned bge model using Task 02
  contract: `snapshot_download(BGE_ONNX_REPO, revision=settings.bge_model_revision,
  cache_dir=settings.model_cache_dir, allow_patterns=BGE_ALLOW_PATTERNS)` then
  `TextEmbedding(model_name=settings.bge_model_id, cache_dir=..., threads=
  settings.worker_onnx_threads, specific_model_path=snapshot_path)`; pin drift
  refused before any download; load/download failures raise sanitized
  `EmbeddingLoadError`; no GPU path.
- Bounded configurable batching (1..256, bool rejected, default 32; no partial
  embedding of invalid inputs) and ONNX thread config; injected fake backends
  preserve order and batch boundaries.
- `embed_texts`/`embed_text` validate 384-dimension finite non-zero outputs,
  reject empty/blank/malformed inputs, output count/dimension/zero/non-finite/
  malformed vectors; never silently change dimensions or echo input text.
- `BgeTokenizerAdapter` implements Task 06 `TokenizerProtocol`, disables raw
  tokenizer truncation for honest raw counts, counts specials consistently
  (hello world = 4), reserves CLS/SEP budget (`SPECIAL_TOKEN_BUDGET = 2`) and
  re-encodes/backoffs to guarantee truncated text fits ceiling; loud typed errors
  with no input/model text in messages; module has no logging.
- Unit tests inject deterministic `FakeRawTokenizer`/`FakeModel` and loader
  factories; no real model download/load in unit suite; real model verification
  remains integration tasks 21A/23A plus recorded cached smoke evidence.

## Findings and resolutions

| Observation | Action |
| --- | --- |
| Task evidence/review records not yet committed | Committed `evidence/ingestion-task-07.md` and this review record including cached real-tokenizer/wrapper smoke output |
| Truncation back-off loop untested with decode→re-encode inflation | Added `InflatingTokenizer` test driving back-off loop; truncation result still <= ceiling |
| Special-token budget 2 implicit | Added named `SPECIAL_TOKEN_BUDGET = 2` with bge CLS/SEP comment |
| `MAX_BATCH_SIZE` acceptance boundary untested | Added max batch accepted test using 256 with injected fake |
| Wrapper load calls do not pass `local_files_only` | Accepted: first-run download is intended with loud failure; Task 25 runbook should document `HF_HUB_OFFLINE=1` / cache seeding for offline reuse; recorded follow-up |
| Pin drift raised as `EmbeddingLoadError` rather than configuration error | Accepted taxonomy: loud typed failure before loader call; tests pin behavior |
| `RawTokenizerProtocol.encode` returns Any/.ids unchecked | Accepted for now; mypy clean; optional tightening later |
| Direct `tokenizers>=0.23.3` dependency added (not in original files list) | Required because embedding imports `tokenizers` directly for pinned tokenizer file; 4 files changed total, `uv sync --frozen` green |

## Verification evidence

- `uv --directory backend run pytest tests/unit/test_embedding.py -q` -> **13
  passed** (12 initial + back-off loop test; max-batch acceptance in config test).
- `./scripts/check.sh` -> ruff format/check clean, mypy 29 files OK, **150 unit
  tests passed**.
- `uv --directory backend sync --frozen` -> exit 0 (91 packages checked).
- Local non-committed smoke (cached real bge tokenizer snapshot):
  `count_tokens("hello world")=4`, raw long count 1002,
  `truncate_to_tokens(long,512)` count 512, short text preserved.
- Local non-committed cached-model smoke (`HF_HUB_OFFLINE=1`, real wrapper):
  embedding dim 384, finite, norm > 0; tokenizer count 4; batch outputs
  `[384, 384]`.
- Evidence summary: `evidence/ingestion-task-07.md`.

## Follow-ups

- Task 08/09: wrapper `.tokenizer` and `.embed_texts` are ready for pipeline
  injection; real model loads verified integration tasks 21A/23A.
- Task 25 runbook: document model cache seeding + `HF_HUB_OFFLINE=1` offline
  behavior and cache miss loud failures.
