# Foundation gate evidence — 2026-12-17

- Timestamp (UTC): 2026-12-17T02:25:28Z
- Slice: foundation
- Commit: bf53bce
- ParadeDB digest: `sha256:21518b4005ad4111bdd41a6687ef37ca2abc363d7af30e700900ad6b8cb33e1e`
- Pin verification: well-formed (compose.yaml; registry-verified 2026-12-15)
- Pinned images:

  - `elestio/minio:latest@sha256:25348a257f1ece1b192f25f6cd9854618fa86422ac87b494b5d4e629c556d4bd`
  - `paradedb/paradedb:0.24.1-pg16@sha256:21518b4005ad4111bdd41a6687ef37ca2abc363d7af30e700900ad6b8cb33e1e`
  - `redis:7-alpine@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe`

## Results

| Gate | Command | Exit | Duration (s) | Result |
| --- | --- | --- | --- | --- |
| Supply-chain pins | `compose.yaml` digest extraction | n/a | n/a | PASS |
| Unit/lint/type | `./scripts/check.sh` | 0 | 4 | PASS |
| Integration | `./scripts/integration-tests.sh --slice foundation` | 0 | 32 | PASS |

**Overall: PASS**

## Unit/lint/type output excerpt

```text
46 files already formatted
All checks passed!
Success: no issues found in 21 source files
......................................................................   [100%]
=============================== warnings summary ===============================
.venv/lib/python3.12/site-packages/fastapi/testclient.py:1
  <repo>/backend/.venv/lib/python3.12/site-packages/fastapi/testclient.py:1: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
    from starlette.testclient import TestClient as TestClient  # noqa

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
70 passed, 1 warning in 1.64s
```

## Integration output excerpt

```text
 Container ragg_integration_22430-redis-1  Started
integration-tests: bootstrap (run 1)
CREATE EXTENSION
NOTICE:  extension "vector" already exists, skipping
NOTICE:  extension "pg_search" already exists, skipping
CREATE EXTENSION
CREATE ROLE
ALTER ROLE
CREATE ROLE
ALTER ROLE
CREATE ROLE
ALTER ROLE
CREATE ROLE
ALTER ROLE
ALTER SCHEMA
GRANT
GRANT
GRANT ROLE
GRANT
bootstrap-db: extensions and roles ensured
integration-tests: bootstrap (run 2, idempotency)
CREATE EXTENSION
NOTICE:  extension "vector" already exists, skipping
NOTICE:  extension "pg_search" already exists, skipping
CREATE EXTENSION
ALTER ROLE
ALTER ROLE
ALTER ROLE
ALTER ROLE
ALTER SCHEMA
GRANT
GRANT
NOTICE:  role "rag_migrator" has already been granted membership in role "rag_provision_owner" by role "postgres"
GRANT ROLE
GRANT
bootstrap-db: extensions and roles ensured
integration-tests: alembic upgrade head
integration-tests: running pytest tests/integration
................                                                         [100%]
16 passed in 6.17s
```

Raw CI logs remain CI artifacts; this file contains no secrets or environment values.
