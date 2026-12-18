# Ingestion Task 05 evidence — parsers and observed locators

- Date (UTC): 2026-12-18
- Branch: `ingestion/task-05-parsers`
- Spec: `specs/02-ingestion-tasks.md` Task 05

## Changes

- `backend/app/ingestion/parsers.py`: pure in-memory parsers for PDF (PyMuPDF
  per observed page), DOCX (python-docx paragraphs), and UTF-8 plain text;
  frozen `ParsedSegment`/`ParsedDocument` results with locators and observed
  page numbers; typed `ParsingError` hierarchy
  (`NoExtractableTextError`, `CorruptDocumentError`,
  `UnsupportedFileTypeError`); `parse_document` dispatch with case/parameter
  media-type normalization; safe fixed error messages.
- `backend/tests/unit/test_parsers.py`: 20 unit tests using Task 04 fixtures
  and synthetic generated PDFs/DOCX covering observed pages/markers, page
  isolation, blank page skipping, image-only/corrupt/encrypted PDF,
  corrupt/blank DOCX, plain-text locators/BOM/newlines/invalid UTF-8, long
  prose, threshold boundary at 19/20 chars, unsupported types, non-positive
  threshold, and error content safety.

## Verification

```text
$ uv --directory backend run pytest tests/unit/test_parsers.py -q
20 passed

$ ./scripts/check.sh
55 files already formatted
All checks passed!
Success: no issues found in 27 source files
121 passed, 6 warnings in 1.45s
exit 0
```

## PR #12 review note applied

- Encrypted PDFs (`needs_pass`) fail as `CorruptDocumentError("PDF is encrypted
  or unreadable")`, never as no-extractable-text; test asserts no password or
  fixture content appears in the error.

- Parser locators observed:
  - PDF segment: `page_number = n`, `locator = {"type":"page","page":n}`;
    only text-bearing pages appear (`[1,3]` for a blank middle page).
  - DOCX/plain segments: `page_number = None`,
    `locator = {"type":"paragraphs","start":n,"end":m}` with 1-based observed
    paragraph indices; blank DOCX paragraphs skipped while preserving indices.
  - Image-only fixture -> `NoExtractableTextError("no extractable text")`;
    corrupt fixture/empty/invalid bytes -> `CorruptDocumentError`; unsupported
    media -> `UnsupportedFileTypeError`.
- No DB/network/model imports/side effects; parser errors never echo content.
- Review record: `docs/reviews/ingestion-task-05.md` (GLM-5.3-Flash pass; no
  blocking/important findings; docstring/comment clarifications applied).
