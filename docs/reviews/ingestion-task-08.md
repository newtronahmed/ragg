# Review: Ingestion Task 08 — GLiNER extraction and deterministic normalization

- Date: 2026-12-18
- Branch: `ingestion/task-08-entities`
- Spec: `specs/02-ingestion-tasks.md` Task 08, `specs/02-ingestion-plan.md`,
  `specs/02-ingestion-slice.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass after fixes; no remaining blocking/important findings

## Acceptance checks

- Fixed canonical schema only: model labels in `GLINER_MODEL_LABELS`
  (`organization`, `date`, `money`, `reference id`) map deterministically via
  `GLINER_LABEL_TO_TYPE` to `organizations`, `dates`, `monetary_values`,
  `reference_ids`; no BERT/other extractor path; pinned model ID/revision drift
  rejected before load; lazy/cached loader uses `GLINER_MODEL_ID`,
  `GLINER_MODEL_REVISION`, `GLINER_ONNX_FILE`, `GLINER_ALLOW_PATTERNS`,
  `settings.model_cache_dir`, `execution_provider="cpu"`; loud typed sanitized
  `EntityLoadError`; injectable fake `extract_fn`/`model_factory` for unit tests;
  thread-safe lazy loader (4-worker barrier test loads once).
- Every emitted entity is a frozen `ExtractedEntity` with canonical type,
  preserved `raw_text`, `normalized`, and `0 <= start_offset < end_offset <=
  len(content)`; spans with non-integral/bool/negative/reversed/out-of-range
  offsets or mismatched raw text/unknown labels are deterministically rejected;
  duplicates dedupe deterministically by highest score with sorted output;
  malformed top-level output raises `EntityOutputError`; invalid rows impossible.
- Normalization deterministic only: unambiguous dates -> `{"date": ISO}`;
  explicit-currency money -> `{"amount": float, "currency": ISO}` (no currency or
  ambiguous format -> null); organizations/reference_ids normalized null;
  unsupported type raises ValueError; raw_text always preserved.
- Unit tests use injected fakes only (no DB/model download): fixed schema
  passing, UTF-8/non-ASCII offsets, invalid spans/duplicates, date
  variants/ambiguity/leap years, money explicit/without/ambiguous/comma-decimal
  /prefixed symbols, empty results, malformed output, input validation,
  sanitized errors, pinned loader args, pin drift, config, thread safety.

## Findings and resolutions

| Severity | Location | Finding | Action |
| --- | --- | --- | --- |
| Important | `normalize_money` | Comma-decimal amounts (`450,50 EUR`, `1.234,56 EUR`, `12,50 USD`) silently misparsed as wrong scale/prefix | Tightened amount token regex with dot/comma boundary lookarounds; validated only US-thousands or plain-dot shapes before `Decimal`; ambiguous comma-decimal shapes return null; added null tests for all ambiguous variants |
| Minor | money symbols | Prefixed `$` forms (`C$`, `A$`, `HK$`, etc.) collapsed to USD; `¥` ambiguous | Added prefixed symbol mapping (US$/CA$/C$/AU$/A$/HK$/NZ$/S$/R$) stripped before bare-symbol scan; tests for CAD/AUD/HKD; bare `$`->USD and `¥`->JPY convention retained |
| Minor | money multiple amounts | `"$5 and $10"` silently used first amount | Now returns null unless exactly one amount token matches; added test |
| Minor | pin drift taxonomy | Configuration drift raised `EntityLoadError` (implies retryable load failure) | Changed to `EntityConfigurationError` before any loader call; test updated |
| Minor | offsets type | Strict `isinstance(int)` would silently drop future numpy integer spans | Accept `numbers.Integral` (excluding bool), convert to Python int; tests unchanged plus existing rejection cases |
| Minor | ONNX threads | fast-gliner `from_pretrained` has no thread kwarg (kwargs forwarded to snapshot_download) | Added code comment; extraction serialized by `_extract_lock`; thread behavior verified in integration tasks 21A/23A; noted follow-up |
| Minor | blank content | Blank content shortcuts extractor returning `()` without model call | Accepted/documented deterministic shortcut; pipeline treats zero chunks as failure before extraction |
| Minor | rejected candidates | Rejected candidates are silently skipped with no count signal | Accepted for Task 08 (invalid rows impossible); Task 09 pipeline can surface parser/extraction warning counts if needed |

## PR #15 review notes (2026-12-22)

- Fixed `normalize_money` sign handling: leading `-$100`, `-€450.50`, `-£1,000`,
  `-US$50`, `-100 USD` normalize as negative; parentheses `($100)`/`(USD 100)`
  and minus not attached to the amount return null instead of silently flipping.
- Rejected scale suffixes (`$10M`, `$2.5K`, `$1.2B`, `$5 million`, `EUR 3.4bn`,
  `GBP 2 billion`) by matching a scale-suffix pattern immediately after the
  amount -> null.
- Precompiled prefixed currency symbol patterns at module level with left
  letter-boundary `(?<![A-Za-z])`; `for$100`/`totals$100` stay USD (not BRL/SGD),
  tests added.
- Simplified duplicate handling to deterministic first-wins dict keyed by
  `(type, start_offset, end_offset, raw_text)`; score-based dedupe removed since
  identical entities had no exposed score difference.
- Re-ran `pytest tests/unit/test_entities.py -q` -> **85 passed**;
  `./scripts/check.sh` -> ruff/mypy clean, **235 unit tests passed**.

## Verification evidence

- `uv --directory backend run pytest tests/unit/test_entities.py -q` -> **85
  passed** (parametrized normalization/offset/failure matrix; initial 60 plus
  prefixed/ambiguous money, sign/scale/parentheses boundary cases, and pin-drift
  updates).
- `./scripts/check.sh` -> ruff format/check clean, mypy 30 files OK, **235 unit
  tests passed**.
- Local non-committed cached offline real extractor smoke (`HF_HUB_OFFLINE=1`):
  5 entities; organizations Acme (0-16)/Beta (59-76) normalized None; date
  March 14, 2026 -> `{"date":"2026-03-14"}` offsets 80-94; money
  `$12,500.00 USD` -> `{"amount":12500.0,"currency":"USD"}` offsets 99-113;
  reference SKU-7788 normalized None offsets 126-134; all slices match.
- Evidence summary: `evidence/ingestion-task-08.md`.

## Follow-ups

- Task 09 pipeline consumes `(type, raw_text, normalized, start_offset,
  end_offset)` rows for `chunk_entities` and chunk `entities` JSONB.
- Integration tasks 21A/23A verify real GLiNER model load/extraction in the
  pinned harness; documented smoke provides local cache evidence.
