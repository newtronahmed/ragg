# Ingestion Task 04 evidence — synthetic fixtures and ground truth

- Date (UTC): 2026-12-17
- Branch: `ingestion/task-04-fixtures`
- Spec: `specs/02-ingestion-tasks.md` Task 04

## Changes

- `scripts/generate-ingestion-fixtures.py`: deterministic generator (`--check`
  validator) for synthetic plain text, long truncation-trigger text, single-
  page PDF, 3-page PDF, table/multi-column PDF best-effort, DOCX, image-only
  PDF, and corrupt PDF; writes `tests/fixtures/ingestion/ground_truth.json`
  with markers, page/paragraph locator facts, failure categories, sizes, and
  SHA-256 checksums.
- `tests/fixtures/ingestion/*`: eight committed synthetic fixtures plus ground
  truth JSON; all text synthetic test-only markers, no production/copyrighted
  content.
- `backend/tests/unit/test_ingestion_fixtures.py`: eight unit tests resolving
  fixture directory from repo root and independently validating files, markers,
  observed page numbers, paragraph ranges, image-only/corrupt failure behavior,
  truncation trigger, checksums, and generator `--check` subprocess exit/stdout/
  stderr.

## Fixture inventory

| Fixture | Media type | Size (bytes) | SHA-256 | Expected |
| --- | --- | --- | --- | --- |
| `plain_text.txt` | `text/plain` | 259 | `3ee65c56eb43845960da0e482906cccfa7e4dcc473fa6aadd72f0203609f29a6` | success, 4 paragraphs |
| `long_prose.txt` | `text/plain` | 8435 | `9a37dfd90617793d1c00d14344d1cd3c40126a2e3a5ead25f43623998ff31f89` | success, truncation trigger >512 tokens |
| `text_single_page.pdf` | `application/pdf` | 1472 | `b6ff0cb39ea67faee4f82e28c834311d6878b348f6d276a30221f2cb4c6b28c6` | success, page 1 markers |
| `text_multi_page.pdf` | `application/pdf` | 2362 | `440ea7466cabee7e904ac16bfc5966048f8d709b6cf29b9e0602092379350142` | success, pages 1–3 distinct markers |
| `table_multicolumn.pdf` | `application/pdf` | 2616 | `1a9a79248de11cfeff4f34fe1f9f12b1eebbf0c63727380cb46fd19fc51806ee` | success best-effort, page 1 two-column markers |
| `docx_prose.docx` | `application/vnd.openxmlformats-officedocument.wordprocessingml.document` | 36752 | `e2f3597b0f903013470ea88390302c69902daf531da099a9fc82c0ef25390130` | success, 5 paragraphs range 1..5 |
| `image_only.pdf` | `application/pdf` | 3563 | `4260955558e7f53787bbfce4ef13df051f317a3757989054add0ca69be3963ce` | failure `no_extractable_text`, image present, no text |
| `corrupt.pdf` | `application/pdf` | 67 | `da59e8f9efa694883cadab3827981fc8a360be7cda697d07d1cd6f870805c660` | failure `corrupt_pdf`, open raises `FileDataError` |

- `ground_truth.json` SHA-256:
  `e8a67b5f6632fd902ffc79e92fcd7cfc6817d38ff6dad30a8e7e1de0e5b802f5`
  (contains per-fixture `size_bytes` and `sha256`).

## Verification

```text
$ uv --directory backend run python ../scripts/generate-ingestion-fixtures.py
generate-ingestion-fixtures: wrote (8 fixtures)
exit 0

$ uv --directory backend run python ../scripts/generate-ingestion-fixtures.py
generate-ingestion-fixtures: wrote (8 fixtures)
exit 0
# sha256sum of all fixture files before/after second run: identical
deterministic-ok

$ uv --directory backend run python ../scripts/generate-ingestion-fixtures.py --check
generate-ingestion-fixtures: check ok (8 fixtures)
exit 0 (stderr empty)

$ uv --directory backend run pytest tests/unit/test_ingestion_fixtures.py -q
8 passed

$ ./scripts/check.sh
53 files already formatted
All checks passed!
Success: no issues found in 26 source files
101 passed, 6 warnings in 4.44s
exit 0
```

- No secrets, document content, or production/copyrighted material; all
  fixture text is synthetic marker text.
- Review record: `docs/reviews/ingestion-task-04.md` (GLM-5.3-Flash pass;
  marker typo fixed, image-only ground-truth field cleaned, validator/tests
  tightened).
