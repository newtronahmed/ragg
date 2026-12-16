# Review: Foundation tasks 15-17

- Date: 2026-12-16
- Range: branch `foundation/tasks-15-17-auth-api`
- Spec: `specs/01-foundation-tasks.md` Tasks 15-17, `specs/01-foundation-slice.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass; no blocking or important findings

## Findings

| Severity | Location | Finding | Action |
| --- | --- | --- | --- |
| Minor | `backend/app/main.py` | Silent metric drop on ValueError in middleware | Added bounded-label guard warning log |
| Minor | `backend/app/api/health.py` | Session adapter silently ignored args | Raises ValueError if parameterized invariant queries passed |
| Minor | `backend/app/auth/principal.py` | `verify_api_key` not on runtime DB path | Added docstring noting it is for non-DB verification/CLI paths |
| Minor | `backend/app/main.py` | Unknown HTTP methods counted as GET | Accepted bounded fallback for now; no correctness impact (405 still recorded) |
| Minor | `/metrics` and `/health` | Unauthenticated; must be internal-network-only | Recorded as deployment/runbook requirement for later slice |
| Note | `test_me_contract.py` / evidence | Live integration is hand-run script, committed harness arrives Task 18/22 | Tracked for checkpoint integration gates |
| Note | evidence | No commit hash in intermediate evidence; Task 24 owns formal evidence format | Collect at Task 24/25 gate summary |

## What was verified

- Task 15: SHA-256 deterministic hash (64 hex), non-secret 8-char prefix,
  constant-time compare, bearer parsing, RLS-compatible transaction-local
  `app.lookup_key_hash` lookup, `AuthenticationError` for missing/wrong/
  malformed/revoked/unset-context, transaction-local `app.tenant_id`,
  `last_used_at` touch, `PrincipalResolver` protocol.
- Task 16: `create_app` settings/engine/sessionmaker/metrics state, lazy module
  `app` attribute, production `EVAL_LOG_QUERIES=true` rejection, `/me` metadata
  only (never key), 401 contract, request logging middleware with request_id /
  tenant_id / method / endpoint / status_class / latency and no secret/content,
  X-Request-ID header, dependency override tests.
- Task 17: `/health` successful 200, 503 with safe violation codes only for
  unsafe role/missing partition; `/metrics` Prometheus text with bounded labels
  and no forbidden IDs; live pinned stack TestClient integration:
  provision -> `/me` 401 missing / 200 valid -> `/health` 200 -> `/metrics` 200
  expected series/no forbidden labels -> deprovision.
- `./scripts/check.sh`: ruff format/check OK, mypy 21 files OK, pytest 69 passed;
  `python -m app.cli verify-invariants` ok.

## PR #4 review notes (2026-12-16)

- Route normalization now uses `request.scope["route"].path` template when available, preserving bounded labels for future parameterized endpoints like `/documents/{id}`; unit tested.
- `create_app()` now wires `SafeJsonFormatter` onto `app.api` logger handler once, activating redaction at runtime.
- `last_used_at` update throttled to at most once per minute per key (`AND (last_used_at IS NULL OR last_used_at < CURRENT_TIMESTAMP - INTERVAL '1 minute')`), reducing row-lock contention.
- Re-ran `./scripts/check.sh`: ruff/mypy OK, pytest 70 passed (added route-template test).

## Follow-ups

- Integration tests Tasks 18-23 prove real-policy auth lookup, pool-reuse GUC
  hygiene, audit/API contract on pinned stack.
- Deployment/runbook Task 25 must document `/metrics` and `/health` internal
  network exposure only.
- Human/CODEOWNER review remains required for specs/decisions/API contracts.
