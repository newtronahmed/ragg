# Review: Foundation tasks 06-08

- Date: 2026-12-15
- Range: branch `foundation/tasks-06-08-core` (config, observability, DB tenant context)
- Spec: `specs/01-foundation-tasks.md` Tasks 06-08, `specs/01-foundation-slice.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass; no remaining blocking/important findings

## Findings

| Severity | Location | Finding | Reference | Action |
| --- | --- | --- | --- | --- |
| Important | `backend/app/observability/logging.py` | Formatter did not redact message or exception channels (only extras) | Task 07 acceptance / DECISIONS §13.1 | Added pattern-based `redact_text` applied to message, exception, and string extra values; added tests for message/exception secret leakage |
| Minor | `backend/app/core/config.py` | `ENV` guard matched only exact lowercase production; `prod` could evade | Task 06 | Changed `env` to `Literal["development","test","production"]`; invalid ENV now fails construction; test added |
| Minor | `backend/tests/unit/test_config.py` | Missing-env test covered only one field | Task 06 | Parametrized over all seven required fields |
| Minor | `backend/app/observability/logging.py` | Near-miss key names (e.g., `X-API-Key`, `proxy-authorization`) passed redaction | Task 07 | Added sensitive key-family substring rules and test for `X-API-Key` |
| Minor | `backend/app/observability/metrics.py` | Future `/conversations` endpoints in label allow-list without comment | Task 07 | Marked reserved for multi-turn milestone |
| Minor | `backend/app/observability/logging.py` | Pattern redaction is best-effort; non-sensitive keys with secret-like values not scrubbed | Task 07/16 | Documented residual limitation; string extra values now passed through `redact_text` |
| Note | `backend/app/core/db.py` | `tenant_transaction` is an async context manager; Task 16 must wrap in FastAPI dependency | Task 16 note | Carried to Task 16 implementation |
| Note | `backend/app/core/config.py` | `database_url` interpolates password into string; ensure no error/log path reprs it | Task 16 note | Leave for engine wiring/observability review |

## Verification evidence

- `./scripts/check.sh`: ruff format/check OK; mypy `app` 7 source files OK; pytest tests/unit 25 passed in 0.27s
- Post-review polish: non-sensitive string extra values now pass through `redact_text`; `./scripts/check.sh` rerun green (25 passed)
- Evidence summary: `evidence/foundation-tasks-06-08.md`

## PR #1 review follow-up (2026-12-15)

| Severity | Location | Finding | Action |
| --- | --- | --- | --- |
| Bug (should fix) | `backend/app/core/config.py` | `quote_plus` encoded spaces as `+`; asyncpg treats `+` literally, corrupting DB passwords with spaces | Switched to `urllib.parse.quote(..., safe="")`; updated URL test expects `%20`; added case-insensitive ENV normalization test |
| Minor | `backend/app/observability/metrics.py` | Registry not thread-safe; accepted NaN/Inf; same name could mix counter/histogram | Added `RLock`, finite/non-negative validation, and collision rejection; tests added |
| Minor | `backend/app/observability/logging.py` | `set`/`frozenset` extras bypassed redaction recursion | Sets converted to recursively redacted lists; test added |
| Minor | `backend/app/core/config.py` | `ENV=PRODUCTION` failed literal validation | `env` validator lowercases/strips value; test added |

Re-verification: `./scripts/check.sh` -> ruff OK, mypy OK (7 files), pytest tests/unit 31 passed in 0.32s.

## Follow-ups

- FastAPI dependency wrapper for tenant context arrives in Task 16.
- Keep sensitive log data in extras with sensitive field names, not message interpolation.
- Human/CODEOWNER review of branch/PR remains required.
