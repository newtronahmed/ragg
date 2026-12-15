# Foundation Tasks 06-08 evidence

- Date (UTC): 2026-12-15
- Branch: `foundation/tasks-06-08-core`
- Base commit: initial foundation baseline on `main`
- Slice: foundation

## Task 06 - Config/settings with production guard

- `backend/app/core/config.py`, `backend/tests/unit/test_config.py`
- Verified:
  - default `ENV=development`, `EVAL_LOG_QUERIES=false`, `MINIO_BUCKET=documents`
  - `EVAL_LOG_QUERIES` accepts only `true`/`false`; rejects `yes`, `1`, `enabled`, empty
  - `ENV=production` with `EVAL_LOG_QUERIES=true` rejected
  - invalid `ENV` (e.g., `prod`) rejected
  - missing each required env var (`POSTGRES_DB`, `RAG_APP_DB_USER`, password, Redis password, MinIO endpoint/user/password) raises ValidationError
  - database URL quotes credentials correctly

## Task 07 - Observability foundation

- `backend/app/observability/logging.py`, `metrics.py`, unit tests
- Verified:
  - recursive redaction of sensitive fields (`authorization`, `cookie`, `api_key`, `document_content`, `answer`, `query_text`, `password`, `secret`, `token`)
  - near-miss key families (`X-API-Key`, `proxy-authorization`) redacted
  - JSON formatter redacts message and exception channels (`Bearer ...`, `key=value` forms)
  - metrics registry renders counters/histograms in Prometheus text format
  - forbidden/high-cardinality labels rejected (`tenant_id`, `request_id`, `document_id`, `api_key_id`, unbounded endpoint/outcome values)

## Task 08 - DB engine/session and transaction-local tenant context

- `backend/app/core/db.py`, `backend/tests/unit/test_tenant_context.py`
- Verified:
  - only `set_config('app.tenant_id', :tenant_id, true)` used; session-level `set_config(..., false)` absent
  - executed once inside `session.begin()` before yield; ordering `begin -> execute -> commit`
  - exception inside context rolls back (`begin -> execute -> rollback`)
  - missing/blank/non-UUID tenant rejected before transaction begins with zero session events
  - engine/session factory uses runtime rag_app database URL, pool_size 20, max_overflow 10, pool_pre_ping
- Real pooled connection leak test deferred to Task 21 integration test per task list.

## Command output

```text
$ ./scripts/check.sh
12 files already formatted
All checks passed!
Success: no issues found in 7 source files
31 passed in 0.32s
```

## PR #1 review follow-up

Fixed reviewer findings on the same branch:
- `database_url` uses RFC 3986 percent-encoding (`quote(..., safe="")`), spaces -> `%20`.
- Metrics registry has RLock, finite/non-negative validation, counter/histogram name collision rejection.
- Log redaction handles `set`/`frozenset` values recursively.
- `ENV` value is normalized case-insensitively (`PRODUCTION` accepted, production guard enforced).
- Added tests for each; final `./scripts/check.sh` 31 passed.
