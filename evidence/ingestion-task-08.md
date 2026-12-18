# Ingestion Task 08 evidence — GLiNER extraction and normalization

- Date (UTC): 2026-12-18
- Branch: `ingestion/task-08-entities`
- Spec: `specs/02-ingestion-tasks.md` Task 08

## Changes

- `backend/app/ingestion/entities.py`: typed `EntityExtractionError` hierarchy
  (`EntityLoadError`, `EntityConfigurationError`, `EntityInputError`,
  `EntityOutputError`), frozen `ExtractedEntity(type, raw_text, normalized,
  start_offset, end_offset)`, deterministic `normalize_date`,
  `normalize_money`, `normalize_entity` (fixed canonical schema), and lazy
  thread-safe `GlinerEntityExtractor` using pinned GLiNER model/revision/ONNX
  file/allow-patterns/cache dir, injectable `extract_fn`/`model_factory`,
  fixed raw labels mapping, strict span validation/rejection, deterministic
  score-based dedupe and sort, safe sanitized errors with no logging/content.
- `backend/tests/unit/test_entities.py`: 68 tests (parametrized) using injected
  fakes only; no model download/load.

## Normalization rules pinned

- Dates -> `{"date": "YYYY-MM-DD"}` only when unambiguous and valid:
  ISO `YYYY-MM-DD`/`YYYY/MM/DD`, `Month D, YYYY`, `D Month YYYY`, numeric
  `D/M/YYYY`/`M/D/YYYY` when one component >12 or equal; ambiguous
  `03/04/2026`, missing year/day, invalid dates, leap-year invalid -> null.
- Money -> `{"amount": float, "currency": ISO}` only when exactly one explicit
  currency (symbol/word/ISO code) and exactly one unambiguous amount shape
  (US thousands or plain dot decimal); no currency, conflicting currencies,
  multiple amounts, comma-decimal ambiguous formats -> null.
  Prefix symbols map `C$`->CAD, `A$`->AUD, `HK$`->HKD, `US$`->USD, `NZ$`->NZD,
  `S$`->SGD, `R$`->BRL; bare `$`->USD, `€`->EUR, `£`->GBP, `¥`->JPY.
- `organizations`/`reference_ids` normalized null; raw_text/offsets preserved.
- Unsupported entity type raises `ValueError` from `normalize_entity`.

## Verification

```text
$ uv --directory backend run pytest tests/unit/test_entities.py -q
68 passed

$ ./scripts/check.sh
61 files already formatted
All checks passed!
Success: no issues found in 30 source files
218 passed, 6 warnings in 1.82s
exit 0
```

### Local cached offline real extractor smoke (not part of unit suite)

```text
HF_HUB_OFFLINE=1 run:
count 5
organizations 'Acme Corporation' None 0 16
organizations 'Beta Supplies Ltd' None 59 76
dates 'March 14, 2026' {'date': '2026-03-14'} 80 94
monetary_values '$12,500.00 USD' {'amount': 12500.0, 'currency': 'USD'} 99 113
reference_ids 'SKU-7788' None 126 134
```

All slices `content[start:end] == raw_text`; fixed schema labels pass to the
pinned real model; no invalid rows emitted.

## Test coverage summary

- Fixed schema mapping + offset/text preservation incl. non-ASCII/emoji char
  offsets (UTF-8 byte offset differs from Python character offset).
- Invalid spans/labels/entries rejected deterministically (negative/out-of-range/
  reversed/zero/float/bool offsets, mismatched raw text, unknown labels, non-
  mapping); duplicate rows deduped; rerun equality; output sorted.
- Empty results and blank content shortcut; malformed top-level output raises
  `EntityOutputError`; non-text input raises `EntityInputError`.
- Load/extraction failures sanitized (secret marker absent from error);
  lazy loader called only once with pinned args and cache dir; pin drift raises
  `EntityConfigurationError` before loader; 4-thread barrier test loads once.
- Review record: `docs/reviews/ingestion-task-08.md`.
