# Ingestion Task 07 evidence — bge embedding wrapper and tokenizer adapter

- Date (UTC): 2026-12-18
- Branch: `ingestion/task-07-embedding`
- Spec: `specs/02-ingestion-tasks.md` Task 07

## Changes

- `backend/pyproject.toml` / `backend/uv.lock`: declared direct
  `tokenizers>=0.23.3` dependency (used to load pinned bge tokenizer file).
- `backend/app/ingestion/embedding.py`: typed embedding errors
  (`EmbeddingLoadError`, `EmbeddingConfigurationError`, `EmbeddingInputError`,
  `EmbeddingOutputError`, base `EmbeddingError`), `RawTokenizerProtocol`,
  `BgeTokenizerAdapter` (`count_tokens`, `truncate_to_tokens` with
  special-token ceiling and re-encode backoff), `BgeEmbeddingWrapper` (lazy
  thread-safe pinned load via Task 02 repo/revision/allow-patterns/cache/
  specific_model_path/threads, injectable fake backend/tokenizer/loader
  factories, bounded batch size 1..256 default 32, output 384-dim finite
  non-zero validation, safe errors with no input text, no logging).
- `backend/tests/unit/test_embedding.py`: 13 unit tests using deterministic
  `FakeRawTokenizer`/`FakeModel`; no real model load/download.

## Verification

```text
$ uv --directory backend run pytest tests/unit/test_embedding.py -q
13 passed

$ ./scripts/check.sh
59 files already formatted
All checks passed!
Success: no issues found in 29 source files
150 passed, 6 warnings in 1.40s
exit 0

$ uv --directory backend sync --frozen
Checked 91 packages in 21ms
exit 0
```

### Local cached real-model/tokenizer smoke (not part of unit suite)

```text
# tokenizer only, cached snapshot:
count_tokens('hello world') = 4
raw long count = 1002
truncate_to_tokens(long, 512) -> count 512, chars 3212
truncate_to_tokens('hello world', 5) preserved = True

# real BgeEmbeddingWrapper with HF_HUB_OFFLINE=1 and cached snapshot:
dim 384, norm>0 True, finite True
tokenizer count 4
batch output lengths [384, 384]
```

## Behavior summary

- Pinned load arguments verified in unit fake-loader test:
  `repo_id=Qdrant/bge-small-en-v1.5-onnx-Q`,
  `revision=aa8f8b060edb00e03bfdd08813a2949946c8ba55`,
  `cache_dir=<settings.model_cache_dir>`,
  `allow_patterns=BGE_ALLOW_PATTERNS`, model factory
  `model_name=BAAI/bge-small-en-v1.5`, `threads=settings.worker_onnx_threads`,
  `specific_model_path=<snapshot>`.
- Pin drift settings are rejected loudly before any download; load/download/
  tokenizer failures wrap to safe typed errors containing only exception type
  name (tests plant secrets and assert absent from errors).
- Input validation rejects empty list, blank/whitespace text, strings passed as
  sequence, malformed values; output validation rejects count mismatch,
  dimension !=384, zero vector, NaN/Inf, non-numeric, None/string/object
  vectors.
- Thread-safety test with 4 concurrent callers + barrier proves loader/model/
  tokenizer factories run exactly once; batching test proves order preserved and
  batches `[2,2,1]` for 5 inputs at batch_size 2.
- Truncation test with inflating decode→encode fake proves back-off loop keeps
  re-encoded count <= ceiling; short text preserved without calling truncation.
- No secrets/document content/log output; module has zero logging calls.
- Review record: `docs/reviews/ingestion-task-07.md`.
