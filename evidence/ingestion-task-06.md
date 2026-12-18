# Ingestion Task 06 evidence — token-aware chunking and truncation

- Date (UTC): 2026-12-18
- Branch: `ingestion/task-06-chunking`
- Spec: `specs/02-ingestion-tasks.md` Task 06

## Changes

- `backend/app/ingestion/chunking.py`: `TokenizerProtocol` (`count_tokens`,
  `truncate_to_tokens`), frozen `TextChunk`/`ChunkingResult`, deterministic
  UUID5 chunk IDs from document/attempt/page/locator/ordinal, sentence-boundary
  unit building, oversized-unit binary-search splitting with re-check safety,
  exact character-offset packing with overlap suffixes, PDF page isolation,
  grouped DOCX/plain multi-paragraph chunks with ranged paragraph locators,
  `content` vs truncated `embedding_text` warning metadata and parameter
  validation.
- `backend/tests/unit/test_chunking.py`: 16 tests with deterministic
  `FakeTokenizer`/`CountingTokenizer` covering deterministic IDs/order,
  page-boundary isolation with overlap, budget/overlap measured through
  injected tokenizer, grouped ranged paragraph locators, interrupted paragraph
  runs by PDF pages, grouped zero-overlap no-loss, whitespace-ending overlap
  regression, oversized unit splitting without loss, truncation flag/count and
  invalid adapter rejection, empty segment skipping, fixture DOCX/plain/long
  integration, parameter/UUID validation.

## Verification

```text
$ uv --directory backend run pytest tests/unit/test_chunking.py -q
16 passed

$ ./scripts/check.sh
57 files already formatted
All checks passed!
Success: no issues found in 28 source files
137 passed, 6 warnings in 1.39s
exit 0
```

- Observed behavior:
  - PDF pages never share a chunk; blank/whitespace segments produce no chunks.
  - DOCX fixture at target 100 -> one chunk locator
    `{"type":"paragraphs","start":1,"end":5}`; plain fixture -> one chunk
    `start:1,end:4`.
  - Synthetic 5 paragraph run at target 25/overlap 0.15 -> multiple chunks with
    ranged locators starting at 1, ending at 5, positive adjacent overlap,
    deterministic IDs/locators on rerun.
  - Oversized 250-word unit target 50/overlap 0 -> >=5 chunks, each <=50
    tokens, normalized concatenation equals source.
  - 600-word content with direct target 600/embedding max 512 -> one chunk,
    `content` preserved 600 tokens, `embedding_text` truncated to 512 tokens,
    `embedding_text_truncated=true`, warnings `("embedding_text_truncated",)`,
    chunk warning_count 1, result truncated_chunk_count 1.
  - Regression `"alpha beta \ngamma delta"` target 3/overlap 0.5 -> chunks
    `["alpha beta", "beta \ngamma delta"]`, locator 1..1 (no crash).
- No DB/model/network imports or calls in chunking/tests; deterministic fake
  tokenizers prove measurement delegation.
- Review record: `docs/reviews/ingestion-task-06.md` (GLM-5.3-Flash; important
  grouping issue and blocking whitespace locator bug both fixed and re-reviewed
  clean; PR #13 readability note applied collapsing duplicate packing block,
  check.sh 137 unit tests pass).
