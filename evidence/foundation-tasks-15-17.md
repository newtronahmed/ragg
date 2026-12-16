# Foundation Tasks 15-17 evidence

- Date (UTC): 2026-12-16
- Branch: `foundation/tasks-15-17-auth-api`
- Slice: foundation
- Raw transcript: `evidence/foundation-tasks-15-17-transcript.txt`

## Task 15 - API-key hashing and AuthPrincipal resolver

Files:
- `backend/app/auth/__init__.py`, `backend/app/auth/principal.py`
- `backend/tests/unit/test_auth_resolver.py`

Implemented and unit-tested:
- SHA-256 deterministic hashing (64 hex), non-secret 8-char prefix, constant-time
  `hmac.compare_digest` verification.
- Bearer extraction rejects missing, empty, wrong scheme, whitespace/control
  tokens; accepts case-insensitive `Bearer` scheme.
- `AuthPrincipal` dataclass + `PrincipalResolver` protocol for future JWT swap.
- `ApiKeyResolver` sets transaction-local `app.lookup_key_hash`, queries
  `api_keys` under policy, rejects missing/wrong/revoked keys with
  `AuthenticationError`, then sets transaction-local `app.tenant_id` and
  touches `last_used_at` before returning principal metadata.
- Direct select helper returns no row when lookup context unset or wrong (RLS
  behavior unit-simulated), matching lookup returns row.

## Task 16 - FastAPI app factory, `/me`, request logging

Files:
- `backend/app/main.py`, `backend/app/api/__init__.py`, `backend/app/api/me.py`
- `backend/app/core/db.py` (`get_session` dependency)
- `backend/tests/unit/test_me_contract.py`

Implemented and tested:
- `create_app(settings)` builds engine/sessionmaker/metrics into app state,
  disposes engine on lifespan shutdown; lazy module `app` attribute for
  `app.main:app` so imports in tests do not require env; production
  `EVAL_LOG_QUERIES=true` rejected at settings construction (test).
- `GET /me` returns tenant_id/key_id/key_prefix only (never raw key/prefix
  secret) and 401 for missing/wrong/malformed/revoked bearer keys via resolver.
- Request logging middleware emits structured record with request_id, tenant_id
  (when auth set), method, endpoint, status_class, latency_ms; no authorization
  header/raw key or content logged; X-Request-ID response header; metrics
  incremented with bounded labels.
- Dependency overrides tested with FastAPI TestClient.

## Task 17 - `/health` and `/metrics`

Files:
- `backend/app/api/health.py`, `backend/app/api/metrics.py`,
  `backend/app/main.py` router wiring
- `backend/tests/unit/test_health_metrics.py`

Implemented and tested:
- `/health` adapts AsyncSession to invariant checker protocol; returns 200
  `{"status":"ok"}` when no violations, 503 `{"status":"unhealthy",
  "violations":[{"code":...}]}` with safe codes only (no tenant detail); tests
  cover healthy, role_superuser, partition_missing.
- `/metrics` returns Prometheus text from bounded-label registry; tests confirm
  http_requests_total and http_request_duration_ms series for /health and no
  tenant_id/request_id/document_id/api_key_id labels.
- Live integration against pinned stack with TestClient:
  provision temporary tenant -> `/me` missing=401, valid=200 with metadata;
  `/health`=200 ok; `/metrics`=200 with expected series and forbidden labels
  absent; temporary tenant deprovisioned afterward.
  (Local stale deprovision flags from an earlier downgrade/upgrade test were
  marked deprovisioned before the live check; no code issue.)

## Command output

```text
$ ./scripts/check.sh
37 files already formatted
All checks passed!
Success: no issues found in 21 source files
69 passed, 1 warning in 0.56s
```

Review follow-up polish: middleware logs a warning on bounded-label rejection,
health adapter rejects unexpected query args, `verify_api_key` docstring
clarified, `SafeJsonFormatter` wired into `create_app`, route template labels
normalized, `last_used_at` updates throttled. Final check: ruff/mypy OK, pytest
70 passed; transcript retains the earlier 69-passed run and final command rerun
is in PR update.

`uv --directory backend run python -m app.cli verify-invariants`: `invariants: ok`.

Note: single warning is Starlette/FastAPI TestClient's upstream `httpx`
deprecation notice; tests pass. Future FastAPI upgrade will address.
