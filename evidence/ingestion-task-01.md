# Ingestion Task 01 evidence — dependencies and settings

- Date (UTC): 2026-12-17
- Branch: `ingestion/task-01-deps-config`
- Spec: `specs/02-ingestion-tasks.md` Task 01

## Changes

- `backend/pyproject.toml` / `backend/uv.lock`: added boto3, celery[redis],
  redis, python-multipart, PyMuPDF, python-docx, FastEmbed, psycopg[binary].
- `backend/app/core/config.py`: ingestion/storage/worker/sweeper settings,
  model IDs/revisions/cache dir (relative paths resolved against repo root),
  `sync_database_url` and `broker_url` helpers, numeric/overlap/model-identifier
  validation preserving production query-log guard.
- `backend/tests/unit/test_config.py`: assertions for new defaults, sync URL
  encoding, derived/overridden broker URL + special-char encoding, secret
  redaction of broker override repr, overlap/embedding/limit validators,
  chunk-target <= embedding-window cross-field check, blank model ID
  rejection, minio_secure/cache path.
- `.env.example`: new variable names with safe placeholders/comments.
- `.gitignore`: excludes `backend/.cache/`.

## Verification

```text
$ uv --directory backend sync --frozen
Checked 93 packages in 15ms
exit 0

$ ./scripts/check.sh
46 files already formatted
All checks passed!
Success: no issues found in 21 source files
75 passed in 0.66s
exit 0

# after PR #8 review suggestions
76 passed in 0.64s
exit 0
```

- Import smoke: boto3, celery, redis, multipart, pymupdf, docx, fastembed,
  psycopg imported successfully.
- No secrets, content, or `rag-verification/` edits; no implementation files
  outside Task 01 scope.
- Review record: `docs/reviews/ingestion-task-01.md`.
