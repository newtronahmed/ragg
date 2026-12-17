# Review: Ingestion Task 03 — S3/MinIO storage adapter and bucket bootstrap

- Date: 2026-12-17
- Branch: `ingestion/task-03-storage-adapter`
- Spec: `specs/02-ingestion-tasks.md` Task 03, `specs/02-ingestion-plan.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass; no blocking or important findings

## Acceptance checks

- Bucket ensure: `head_bucket` first, `create_bucket` without ACL/public policy,
  `BucketAlreadyOwnedByYou` race treated idempotently, `BucketAlreadyExists`
  fails loudly; unreachable/failed creation maps to typed errors
  (`StorageBucketError`, `StorageUnavailableError`, `StorageOperationError`);
  runnable `python -m app.storage.bootstrap` with sanitized exit/messages.
- Key helper returns only `tenants/<uuid>/documents/<uuid>/original`, normalizes
  UUID forms, rejects filenames/traversal/non-UUIDs; no presigned URL methods.
- Sync adapter supports put bytes/file-obj, get bytes, delete-with-missing
  success, head/exists; typed/sanitized errors contain only operation + safe
  code/exception type, never credentials/content/exception messages; no
  logging calls in adapter.
- Async wrapper delegates every blocking call through module `_to_thread` bound
  to `asyncio.to_thread` with keyword forwarding; no async boto3/loop misuse.
- Fake boto3 client unit tests cover deterministic/private creation, idempotency,
  key validation, roundtrips, missing semantics, error mapping, no presigned
  calls, bootstrap success/failure/help and sanitization.

## Minor findings and resolutions

| Observation | Action |
| --- | --- |
| Existing bucket privacy assumed (no ACL/policy mutation done); integration harness later verifies anonymous GET denied | Recorded follow-up for Task 20 integration and Task 25 runbook note (pre-created bucket must be private) |
| Test monkeypatched global `asyncio.to_thread` | Added module seam `_to_thread = asyncio.to_thread`; wrapper uses it and test patches/guards module binding instead of stdlib global |
| get-missing error message hardcoded `NoSuchKey` | Now uses sanitized `_safe_error_code(exc)` so actual missing code is reported |
| OSError/TimeoutError mapping branch untested | Added explicit `TimeoutError` and `OSError` fake cases asserting `StorageUnavailableError` and sanitized messages; also NoSuchBucket get case |
| No multipart upload path | Accepted informational: bounded uploads use single `put_object`; revisit if upload ceiling grows |
| `get_bytes` buffers whole object | Accepted informational: future content endpoint (deferred) needs a streaming body method per DECISIONS §9.2 |
| Tautological bootstrap path test | Removed |

## Verification evidence

- `uv --directory backend run pytest tests/unit/test_storage_s3.py -q` -> 17
  tests passed (16 initial + blank-key fail-fast test after PR #10 review).
- `uv --directory backend run python -m app.storage.bootstrap --help` -> exit 0.
- `./scripts/check.sh` -> ruff format/check clean, mypy 26 files OK, **93 unit
  tests passed** (after PR #10 review notes).
- Evidence summary: `evidence/ingestion-task-03.md`.

## PR #10 review notes (2026-12-17)

- Added `_validate_key` fail-fast blank key guard to storage operations
  (put bytes/file-obj, get, delete, exists) before any client call; unit test
  covers blank keys across all operations with zero fake-client calls.
- Documented `put_fileobj` seekable-body expectation because botocore retries
  need to rewind file-like bodies; bounded uploads pass seekable temp files.
- Re-ran `./scripts/check.sh`: ruff/mypy OK, **93 unit tests passed**;
  `test_storage_s3.py` now has 17 tests.

## Follow-ups

- Task 20 integration: assert anonymous GET to stored object is denied against
  real MinIO; Task 25 runbook notes pre-created bucket must already be private.
- Future content endpoint: implement streaming read rather than `get_bytes`.
