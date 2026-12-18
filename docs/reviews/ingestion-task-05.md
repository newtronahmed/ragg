# Review: Ingestion Task 05 — parsers and observed locators

- Date: 2026-12-18
- Branch: `ingestion/task-05-parsers`
- Spec: `specs/02-ingestion-tasks.md` Task 05, `specs/02-ingestion-plan.md`,
  `specs/02-ingestion-slice.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass; no blocking or important findings

## Acceptance checks

- PDF parser iterates real observed pages via `range(document.page_count)` and
  `page.number + 1`; skips empty pages without fabricating numbers; total
  non-whitespace text below `min_extractable_text_chars` raises
  `NoExtractableTextError("no extractable text")`; hard open/page failures
  raise `CorruptDocumentError`; docstring documents PyMuPDF leniency class.
- DOCX parser returns non-empty paragraphs in order with `page_number=None` and
  `{"type":"paragraphs","start":n,"end":m}` 1-based locators preserving actual
  paragraph indices when blanks are skipped; corrupt/blank-only cases typed;
  table-extraction deferral documented.
- Plain-text parser preserves paragraph order with null page and structured
  paragraph locators; BOM/CRLF handled; blank-only raises no text; invalid UTF-8
  raises corrupt error.
- Unsupported media types raise `UnsupportedFileTypeError`; dispatch normalizes
  case/parameters; parser errors use fixed safe messages and do not echo content;
  module imports only stdlib + `docx`/`pymupdf` (no DB/network/model imports).
- Unit tests cover every fixture, observed pages/markers, page isolation, blank
  page skipping, image-only, corrupt PDF/DOCX, DOCX/plain locators, threshold
  19/20 boundary for PDF/plain, long fixture, unsupported type, non-positive
  threshold, and content-safe errors.

## Minor observations

| Observation | Resolution / follow-up |
| --- | --- |
| Openable-but-empty/lenient PDF classified as no-extractable-text, not corrupt | Documented explicitly in `parse_pdf` docstring; both are permanent typed parsing errors |
| Default literal `20` duplicates `MIN_EXTRACTABLE_TEXT_CHARS`; pipeline must inject settings value | Noted as Task 09 pipeline contract point: pipeline tests must assert injected `settings.min_extractable_text_chars` is passed through |
| Cross-page leakage test only enforces `PDF-PAGE-` markers | Accepted deliberate leniency for markers that can legitimately repeat; prefixed markers prove page isolation |
| Frozen dataclass contains mutable locator dict | Later pipeline (Task 09) should copy/wrap locator mappings for immutability by convention |
| DOCX table text intentionally not extracted | Added docstring note; table extraction remains deferred per spec/DECISIONS |

## Verification evidence

- `uv --directory backend run pytest tests/unit/test_parsers.py -q` -> **20
  passed** (19 initial + encrypted-PDF rejection test after PR #12 review).
- `./scripts/check.sh` -> ruff format/check clean, mypy 27 files OK, **121 unit
  tests passed**.
- Evidence summary: `evidence/ingestion-task-05.md`.

## PR #12 review note (2026-12-18)

- Encrypted/password-protected PDFs (`document.needs_pass`) now fail loudly as
  `CorruptDocumentError("PDF is encrypted or unreadable")` instead of falling
  through to no-extractable-text. Added `make_encrypted_pdf` helper and test
  asserting typed error and no password/content leakage; parser suite now has
  20 tests, full unit suite 121 tests.

## Follow-ups

- Task 06 chunking consumes `ParsedDocument.segments` and keeps page boundaries.
- Task 09 pipeline must pass `settings.min_extractable_text_chars` explicitly
  and add a test proving the configured override is honored.
