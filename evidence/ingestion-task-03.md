# Ingestion Task 03 evidence — S3/MinIO storage adapter and bucket bootstrap

- Date (UTC): 2026-12-17
- Branch: `ingestion/task-03-storage-adapter`
- Spec: `specs/02-ingestion-tasks.md` Task 03

## Changes

- `backend/app/storage/s3.py`: typed storage errors, boto3 S3-compatible client
  factory (path-style, s3v4, bounded timeouts/retries, `minio_secure` scheme),
  deterministic `document_object_key`, sync `S3Storage` with idempotent private
  `ensure_bucket`, put bytes/file-obj, get bytes, missing-safe delete,
  head/exists, sanitized error mapping, and `AsyncS3Storage` delegating via
  module `_to_thread = asyncio.to_thread`.
- `backend/app/storage/bootstrap.py`: runnable
  `python -m app.storage.bootstrap` entry point with safe error handling.
- `backend/tests/unit/test_storage_s3.py`: 16 fake-client unit tests covering
  private creation/idempotency/race, key validation, roundtrips, missing
  semantics, error sanitization/classification, async thread delegation,
  bootstrap CLI success/failure/help.

## Verification

```text
$ uv --directory backend run pytest tests/unit/test_storage_s3.py -q
16 passed

$ uv --directory backend run python -m app.storage.bootstrap --help
usage: python -m app.storage.bootstrap [-h]
...
exit 0

$ ./scripts/check.sh
52 files already formatted
All checks passed!
Success: no issues found in 26 source files
92 passed, 1 warning in 2.54s
exit 0
```

- No credentials, document content, or raw exception messages appear in error
  text or bootstrap output; tests assert secret markers are absent.
- No presigned URL API exists on sync/async adapters; fake client never records
  presigned calls.
- Review record: `docs/reviews/ingestion-task-03.md`.
- Follow-ups recorded: Task 20 anonymous-GET privacy assertion; Task 25 runbook
  note for pre-created private bucket; future content endpoint streaming.
