# Review: Ingestion Task 04 — synthetic ingestion fixtures and ground truth

- Date: 2026-12-17
- Branch: `ingestion/task-04-fixtures`
- Spec: `specs/02-ingestion-tasks.md` Task 04, `specs/02-ingestion-plan.md`,
  `specs/02-ingestion-slice.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass after fixes; no blocking or important findings in implementation

## Acceptance checks

- Generator `scripts/generate-ingestion-fixtures.py` writes eight synthetic
  fixtures plus `ground_truth.json`; `--check` validates exact file set,
  SHA-256/size checksums, markers, observed text pages, DOCX/plain paragraph
  text/count, image-only no-text/has-image, and corrupt PDF open failure with
  pinned PyMuPDF; unit test resolves fixture dir from repo root via
  `Path(__file__).resolve().parents[3]`.
- Fixtures cover plain text, long truncation-trigger text, single-page PDF,
  3-page PDF, table/multi-column PDF best-effort, DOCX with five paragraphs and
  locator range 1..5, image-only PDF, corrupt PDF; all content is synthetic
  marker text with no production/copyrighted data.
- Ground truth records names, media types, expected results/failure categories,
  observed page numbers, locator expectations, markers, and checksums; unit
  tests independently parse PDFs/DOCX/text and verify markers, page numbers,
  paragraph ranges, failure semantics, synthetic flag, and checksum integrity.
- Generation is byte-deterministic: two consecutive generator runs produced
  identical SHA-256 for all fixture files.

## Findings and resolutions

| Severity | Location | Finding | Action |
| --- | --- | --- | --- |
| Important (process) | evidence | Task 04 evidence file not yet committed | Committed `evidence/ingestion-task-04.md` with branch, changes, command transcripts, fixture checksums, and review record reference |
| Minor | generator/ground truth | Marker typo `TABLE-MULTICOLUMN-MMARKER` would propagate to downstream gate assertions | Renamed to `TABLE-MULTICOLUMN-MARKER`; regenerated fixtures/ground truth; grep confirms no typo remains |
| Minor | ground truth image-only | `expected_pages` entry conflicted with `expected_page_numbers: []` semantics | Removed `expected_pages` from image-only entry; validator uses explicit `page_count == 1`, empty text, image presence |
| Minor | generator structure validator | `expected_result`/`failure_category` consistency only checked in branches | Enforced globally in `_validate_ground_truth_structure` (failure => non-empty category; success => null category) |
| Minor | unit test subprocess | stderr not asserted empty for `--check` | Added `assert result.stderr == ""` |
| Minor | determinism | Two-run determinism manual; suggested auto-regeneration in `--check` | Kept committed checksum validation in `--check` (portable across macOS/Linux CI); byte-determinism verified via double-run identical SHA-256 evidence. Auto-regeneration would risk platform-specific PDF/DOCX byte differences in Linux CI |
| Minor | checksum/determinism | Fixture bytes initially changed on regeneration | Added deterministic PDF metadata/IDs (`no_new_id=1, reproducible=True`) and normalized DOCX zip timestamps/properties; ground truth now records `size_bytes`/`sha256`; consecutive writes identical |

## Verification evidence

- `uv --directory backend run python ../scripts/generate-ingestion-fixtures.py`
  -> exit 0 (`wrote (8 fixtures)`); consecutive double-run SHA-256 identical.
- `uv --directory backend run python ../scripts/generate-ingestion-fixtures.py
  --check` -> exit 0 (`check ok (8 fixtures)`), stderr empty.
- `uv --directory backend run pytest tests/unit/test_ingestion_fixtures.py -q`
  -> **8 passed**.
- `./scripts/check.sh` -> ruff format/check clean, mypy 26 files OK, **101 unit
  tests passed**.
- Evidence summary: `evidence/ingestion-task-04.md`.

## Follow-ups

- Task 05 parser tests consume these fixtures and ground truth for PDF/DOCX/
  plain-text locator and failure-category assertions.
- Later Gate 5/Gate 6 tasks (23A/23B) reuse the table/image-only/corrupt/long
  fixtures; checksum fields guard against unintended fixture drift.
