# Ingestion Task 09 evidence — pure in-memory pipeline orchestrator

- Date (UTC): 2026-12-22
- Branch: `ingestion/task-09-pipeline`
- Spec: `specs/02-ingestion-tasks.md` Task 09

## Changes

- `backend/app/ingestion/pipeline.py`: typed errors
  (`PipelineError`/`PipelineConfigurationError`/`PipelineInputError`/
  `PipelinePermanentError`/`EmptyChunkOutputError`/`PipelineOutputError`/
  `PipelineDependencyError`), protocols (`EmbeddingProtocol`,
  `EntityExtractorProtocol`), frozen result dataclasses (`PipelineChunk`,
  `PipelineEntityRow`, `PipelineStats`, `PipelineResult`), `IngestionPipeline.process`
  and `run_pipeline`; parse -> chunk -> batched embed -> validate 384-dim
  vectors -> per-chunk extract/validate/sort/dedupe entities -> JSONB + flat rows
  -> stats/warning counts; no DB/storage/network/event-loop imports; no logging;
  sanitized errors.
- `backend/app/ingestion/model_config.py`: centralized
  `EMBEDDING_DIMENSION = 384`.
- `backend/app/ingestion/embedding.py`: imports `EMBEDDING_DIMENSION` from
  `model_config` (refactor at integration point; tests unchanged).
- `backend/app/ingestion/entities.py`: deferred `fast_gliner` import inside
  `_ensure_model` so pipeline/unit fake imports do not eagerly import ONNX
  package (Task 08 file touched at integration point).
- `backend/tests/unit/test_pipeline.py`: 14 tests with deterministic fake
  tokenizer/embedder/extractor covering fixtures, locators, truncation warnings,
  entity flattening/sorting/dedupe, failure classes, threshold injection,
  dependency/output error sanitization (incl mapping-vector rejection and
  permanent wrapper error mapping), config/input validation, AST import purity,
  deterministic reruns.

## Verification

```text
$ uv --directory backend run pytest tests/unit/test_pipeline.py -q
14 passed

$ ./scripts/check.sh
63 files already formatted
All checks passed!
Success: no issues found in 31 source files
249 passed, 6 warnings in 6.76s
exit 0
```

## PR #16 review notes applied

- Embedding output validation rejects per-vector Mapping objects (numeric-key
  dict) in addition to str/bytes/None; test added.
- Deferred `fast_gliner` import inside model-load try boundary: ImportError
  wraps as sanitized `EntityLoadError`; test asserts no secret/path leakage.
- Known permanent wrapper configuration/input/output errors map to
  `PipelinePermanentError`; load/generic failures remain
  `PipelineDependencyError` transient. Pipeline tests now 14, full unit suite
  249.

### Local cached offline smoke (not part of unit suite)

Used `HF_HUB_OFFLINE=1` with real cached `BgeEmbeddingWrapper` and
`GlinerEntityExtractor` wrappers against synthetic Task 04 fixtures:

```text
docx 1 {'type': 'paragraphs', 'start': 1, 'end': 5} 384 2
 entity organizations 'Acme Synthetic Corp' None 96 115
 entity dates 'March 14, 2026' {'date': '2026-03-14'} 158 172
stats media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document', source_bytes=36752, segment_count=5, chunk_count=1, entity_count=2
plain 1 {'type': 'paragraphs', 'start': 1, 'end': 4} PipelineStats(... source_bytes=259, segment_count=4, chunk_count=1, entity_count=0) warnings {}
```

- Real wrapper smoke verified 384-dim finite nonzero embedding, observed DOCX
  paragraph range 1..5, date normalization ISO, plain paragraph range 1..4,
  warning_counts empty when no truncation.
- Unit tests cover:
  - plain fixture chunk locator 1..4, 2 ref entities normalized None, entity
    rows/JSONB flattening, stats/warnings, embed single batch call, rerun equality;
  - PDF single page locator page 1 + PRD-1001 ref; multi-page target 8 splits
    pages with page_numbers 1/2/3, locators page n, no cross-page markers,
    entities org/date/ref, rerun equality;
  - DOCX fixture locator paragraphs 1..5, org/date/ref rows normalized offsets;
  - long fixture target 600 > embedding max 512 -> truncated chunks flagged,
    content full preserved, embedding_text <=512 words, warning_counts/
    truncation_warning_count consistent, combined content equals source;
  - scanned/corrupt/unsupported typed errors before dependency calls; empty
    chunks raises `EmptyChunkOutputError` permanent error;
  - min_extractable_text_chars injection (strict fails, lenient succeeds);
  - dependency exceptions/output errors sanitized (secret markers absent);
  - invalid config/input matrix rejected; table PDF fixture wrapper run;
  - AST import purity no SQLAlchemy/DB/storage/network/event loop imports.
- Review record: `docs/reviews/ingestion-task-09.md` (GLM-5.3-Flash: no
  blocking/important findings; minor constant/import/mapping/test items
  addressed; Task 14A error-classification follow-up recorded).
