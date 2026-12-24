# Review: Ingestion Task 09 — pure in-memory ingestion pipeline orchestrator

- Date: 2026-12-22
- Branch: `ingestion/task-09-pipeline`
- Spec: `specs/02-ingestion-tasks.md` Task 09, `specs/02-ingestion-plan.md`,
  `specs/02-ingestion-slice.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass; no blocking or important findings

## Acceptance checks

- Input contract: bytes/media type/document_id/attempt_id/document_name plus
  injected `TokenizerProtocol`/`EmbeddingProtocol`/`EntityExtractorProtocol`;
  config validated (`PipelineConfigurationError`) and inputs validated
  (`PipelineInputError`).
- Output contract: ordered frozen `PipelineChunk` (
  `chunk_id/document_id/document_name/content/embedding_text/384-dim embedding/
  page_number/locator/entities JSONB/content_token_count/warnings`), flattened
  `PipelineEntityRow` rows linked by `chunk_id` with normalized/offsets, bounded
  `warning_counts` including `embedding_text_truncated`, deterministic
  `PipelineStats` (media_type/source_bytes/segment_count/chunk_count/entity_count).
- Parsers provide observed locators only; PDF chunks never span pages (multi-page
  fixture test with marker isolation); DOCX/plain grouped ranged paragraph
  locators preserved.
- Scanned/image-only (`NoExtractableTextError`), corrupt PDF/DOCX
  (`CorruptDocumentError`), unsupported media (`UnsupportedFileTypeError`)
  propagate typed before dependencies are called with zero chunks; zero chunk
  output raises `EmptyChunkOutputError(PipelinePermanentError)` before
  embedding/extraction.
- Pure module: AST test ensures no SQLAlchemy/asyncpg/psycopg/boto3/botocore/
  httpx/requests/aiohttp/socket/asyncio/celery/redis/app db-models-storage-
  workers imports in `pipeline.py`; no tenant id or DB/event-loop work; no
  logging; dependency/output errors sanitized to type names, no raw content.
- Deterministic output: identical rerun equality for plain and multi-page PDF;
  chunk ids uuid5 over document/attempt/page/locator/ordinal; entity flatten
  sorted/deduped deterministically; JSONB schema always four canonical keys with
  raw_text/normalized/start/end matching flat rows.
- Unit tests with fake tokenizer/embedder/extractor cover plain, single/multi
  page PDF, DOCX, table PDF, long truncation warnings, entity flattening/sorting/
  dedupe, failure classes, min threshold injection, dependency/output errors,
  config/input validation, purity imports.

## Minor findings and resolutions

| Observation | Action |
| --- | --- |
| `EMBEDDING_DIMENSION = 384` duplicated in pipeline, embedding, and model DDL | Moved constant to `app/ingestion/model_config.py`; pipeline and embedding import it (embedding still re-exports name for existing tests); model DDL remains foundation-owned `VECTOR(384)` |
| Pipeline import pulls `entities` which eagerly imported `fast_gliner`/Settings | Deferred fast-gliner import inside `GlinerEntityExtractor._ensure_model` (Task 08 file touched at integration point); unit injection path no longer imports ONNX package eagerly |
| Mutable dicts/aliasing inside frozen results (`normalized` shared between JSONB and row) | Built separate normalized dict copies for `entities_jsonb` and `PipelineEntityRow`; module docstring notes frozen/ordered dataclasses with defensively copied mapping fields |
| Non-Mapping `normalized` validation branch untested | Added `normalized="not-a-mapping"` invalid-entity case to pipeline output-error tests |
| Deterministic rerun only tested on plain fixture | Added multi-page PDF pipeline rerun equality assertion; PDF/DOCX determinism now covered at pipeline and chunker levels |
| Parser errors vs pipeline permanent errors not unified for worker classification | `_dependency_error` now maps known wrapper configuration/input/output errors (`Embedding{Configuration,Input,Output}Error`, `Entity{Configuration,Input,Output}Error`) to `PipelinePermanentError`; Task 14A still maps `ParsingError` + `PipelinePermanentError` permanent and remaining `PipelineDependencyError` transient |
| Defaults duplicated across pipeline/run_pipeline/chunking/Settings | Noted low-risk; Settings validation and pipeline config validation guard drift |

## PR #16 review notes (2026-12-24)

- `_validate_embedding_output` now rejects individual vector `Mapping`s
  (e.g. numeric-key dict) alongside outer Mapping/str/bytes rejection; added
  dict-vector case to output validation tests.
- Deferred `fast_gliner` import moved inside `_ensure_model`'s try block so
  ImportError/ModuleNotFoundError wraps into sanitized `EntityLoadError`; added
  monkeypatched failing-import test asserting type name only/no secret.
- Known permanent dependency errors from wrappers
  (`Embedding{Configuration,Input,Output}Error`,
  `Entity{Configuration,Input,Output}Error`) now map to
  `PipelinePermanentError` via `_dependency_error`; generic/load errors remain
  `PipelineDependencyError` (retryable). Added permanent error mapping test.
- Re-ran `pytest tests/unit/test_pipeline.py tests/unit/test_entities.py -q` ->
  **99 passed**; `./scripts/check.sh` -> ruff/mypy clean, **249 unit tests
  passed**.

## Verification evidence

- `uv --directory backend run pytest tests/unit/test_pipeline.py -q` -> **14
  passed**.
- `./scripts/check.sh` -> ruff format/check clean, mypy 31 files OK, **249 unit
  tests passed**.
- Local non-committed cached offline smoke (`HF_HUB_OFFLINE=1`, real
  `BgeEmbeddingWrapper` + `GlinerEntityExtractor` wrappers): DOCX fixture -> 1
  chunk locator paragraphs 1..5, 384-dim embedding, 2 entities (org Acme
  Synthetic Corp normalized None; date March 14, 2026 -> `{"date":"2026-03-14"}`);
  plain fixture -> 1 chunk paragraphs 1..4, warnings {}, 0 entities.
- Evidence summary: `evidence/ingestion-task-09.md`.

## Follow-ups

- Task 14A worker failure classification must map `ParsingError` and
  `PipelinePermanentError` to permanent failure (no retry), and
  `PipelineDependencyError` to transient/retryable failure.
- Task 09 pipeline is ready to be wrapped by Task 14 process task with real
  wrappers/settings; Task 21A/23A verify real harness model runs.
