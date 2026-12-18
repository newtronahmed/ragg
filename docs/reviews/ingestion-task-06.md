# Review: Ingestion Task 06 — token-aware chunking and embedding-text truncation

- Date: 2026-12-18
- Branch: `ingestion/task-06-chunking`
- Spec: `specs/02-ingestion-tasks.md` Task 06, `specs/02-ingestion-plan.md`,
  `specs/02-ingestion-slice.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass after fixes; no remaining blocking or important findings

## Acceptance checks

- PDF page segments chunk independently so no chunk spans pages; each chunk
  carries observed `page_number`/locator; empty/whitespace segments skipped.
- DOCX/plain paragraph segments group into multi-paragraph chunks up to the
  token budget with ranged `{"type":"paragraphs","start":n,"end":m}` locators
  from exact paragraph spans intersecting chunk content; runs interrupted by
  PDF page segments are not merged.
- Target budget and ~15% overlap measured through injected `TokenizerProtocol`
  (`count_tokens` / `truncate_to_tokens`), sentence boundaries preferred,
  oversized units split without loss or ceiling breach, deterministic UUID5
  IDs derived from document/attempt/page/locator/global ordinal, deterministic
  order.
- `content` preserves full observed text (chunk spans in group text tracked by
  exact character offsets; stripped edges only); `embedding_text` truncated at
  embedding ceiling via injected tokenizer with
  `embedding_text_truncated`/warning flag/count and aggregate
  `truncated_chunk_count`/`warning_count`; invalid adapter truncation output
  rejected loudly.
- Unit tests use deterministic fake tokenizers only (no DB/model/network),
  prove budget/overlap, page isolation, grouped ranged locators, deterministic
  IDs/order, oversized split, truncation flag/count, empty pages, fixture
  DOCX/plain/long integration, parameter validation, invalid adapter handling.

## Findings and resolutions

| Severity | Location | Finding | Action |
| --- | --- | --- | --- |
| Important | `chunking.py` grouping | Per-paragraph chunks made ~400-token budget/overlap inert for DOCX/plain and did not use ranged paragraph locators anticipated by DECISIONS §4.1 | Grouped consecutive `page_number=None` paragraph segments into multi-paragraph chunks with ranged paragraph locators computed from observed paragraph spans; added grouping/ranged-locator/overlap test; updated fixture expectations (DOCX 1..5, plain 1..4 at target 100) |
| Blocking (re-review) | `chunking.py` locator mapping | Find-based content→locator mapping crashed on valid whitespace-ending units with overlap (stripped content not a substring of group text) | Replaced find/search bookkeeping with exact character-offset tracking: units carry `[char_start,char_end)` spans, `_pack_segment` returns packed content + trimmed offsets, overlap suffix offset maps into previous content/group spans, ranged locator intersects exact chunk span; removed crash path entirely |
| Minor (re-review) | tests | Missing interrupted-run isolation and grouped zero-overlap no-loss tests | Added `test_paragraph_run_interrupted_by_pdf_page_is_not_merged`, `test_grouped_paragraphs_with_zero_overlap_preserve_all_content`, and exact whitespace-overlap regression test |
| Minor | `chunking.py` | Binary-search monotonicity assumption and truncation unreachable under validated settings | Documented monotonicity assumption + recheck safety nets; documented embedding truncation as defensive path (tested with direct target 600 > embedding 512 call) |
| Minor | `TextChunk.locator` mutable dict; banker's rounding; protocol not runtime_checkable | Deferred/optional: locator dict copied per chunk; real setting 400×0.15=60 exact; Task 07/09 can wrap/add runtime_checkable if needed |

## Verification evidence

- `uv --directory backend run pytest tests/unit/test_chunking.py -q` -> **16
  passed**.
- `./scripts/check.sh` -> ruff format/check clean, mypy 28 files OK, **137 unit
  tests passed**.
- Evidence summary: `evidence/ingestion-task-06.md`.

## PR #13 review notes (2026-12-18)

- Collapsed the duplicate no-overlap packing block in `_pack_segment` into a
  single fallback path after overlap blocking (`span_start = None`), preserving
  behavior; re-ran `./scripts/check.sh`: ruff/mypy OK, **137 unit tests passed**.
- Confirmed attempt-scoped deterministic chunk IDs are intentional for atomic
  attempt replacement without PK collisions.

## Follow-ups

- Task 07 must implement `TokenizerProtocol` (`count_tokens` /
  `truncate_to_tokens`) using the pinned bge tokenizer and adapter.
- Task 09 pipeline injects `settings.chunk_target_tokens`,
  `settings.chunk_overlap_ratio`, `settings.embedding_max_tokens` and copies
  locator mappings for immutable chunk outputs.
