# Review: Foundation tasks 18-23

- Date: 2026-12-17
- Range: branch `foundation/tasks-18-23-integration-gates`
- Spec: `specs/01-foundation-tasks.md` Tasks 18-23, `specs/01-foundation-slice.md` acceptance items, `rag-verification/DECISIONS.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass; no blocking or important findings

## Findings and resolutions

| Severity | Location | Finding | Action |
| --- | --- | --- | --- |
| Minor | `test_provisioning.py` key assertions | Chained assertions could print plaintext key in pytest failure output | Compute `key_length` first; assert only length/count derived values |
| Minor | `test_rls_isolation.py` | Forced-RLS owner role lacked unset-context zero-row assertion | Added transaction without `set_config` asserting 0 rows for all tenant tables as `rag_migrator` |
| Minor | `test_roles.py` / Task 19 | Health role check for unsafe role not exercised end-to-end | Added admin (`postgres` superuser) connection through `check_invariants` asserting `role_superuser` violation |
| Minor | `test_explain.py` | Vector plan did not assert HNSW index use (tiny dataset planner may choose bitmap; Task 23 acceptance only requires target partition pruning) | Accepted as-is; index existence still asserted in provisioning test; recall/HNSW measurement remains Gate 2 |
| Minor | `test_provisioning.py` / `conftest.py` cleanup | Cleanup failure could mask original failure silently | Wrapped cleanup with exception warning to stderr while not masking test failure |
| Minor | `test_roles.py` / `test_rls_isolation.py` | Hardcoded canonical role names vs configurable env | Accepted for pinned integration env; canonical names match contract |
| Minor | `scripts/integration-tests.sh` | Trap installed after temp env file creation; free-port TOCTOU | Window is theoretical and port collision fails loudly with teardown; accepted |
| Minor | `scripts/bootstrap-db.sh` | Implicit project targeting via `COMPOSE_PROJECT_NAME` | Added comment documenting project inference |
| Note | `test_explain.py` | `EXPLAIN ANALYZE` optional not used | Not required by Task 23 AC |

## Verification evidence

- `./scripts/check.sh`: ruff format/check OK, mypy 21 source files OK, pytest 70 passed (1 upstream Starlette/httpx deprecation warning)
- `./scripts/integration-tests.sh --slice foundation`: isolated pinned stack, bootstrap twice, migrations, **16 integration tests passed in 2.55s**; transcript at `evidence/foundation-tasks-18-23-transcript.txt`
- Selector runs verified: `--test roles`, `--test provisioning`, `--test isolation`, `--test pool`, `--test audit-api`, `--test explain`, `--test smoke`
- Harness fix: initial race where ParadeDB init temporary server satisfied local-socket healthcheck; compose healthcheck now probes TCP (`pg_isready -h 127.0.0.1`) and harness also checks TCP port readiness before bootstrap/migrate.

## PR #5 review notes (2026-12-17)

- Added companion `rag_app` `EXPLAIN` checks inside a `set_config('app.tenant_id', ..., true)` transaction for both vector partition pruning and BM25 child index use (`test_explain.py`); verified `./scripts/integration-tests.sh --slice foundation --test explain` passes.
- Bootstrap idempotency/port-allocation TOCTOU and compose TCP healthcheck notes accepted as documented.
- Re-ran `./scripts/check.sh`: 70 unit tests, ruff, mypy OK.

## Follow-ups

- Task 24/25 formal gate summary/CI integration job and runbooks.
- Gate 2 exact-kNN/HNSW recall benchmark remains future measurement work.
- Human/CODEOWNER review required for integration harness and compose changes.
