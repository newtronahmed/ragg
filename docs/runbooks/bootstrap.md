# Bootstrap runbook

Status: Active for local/v1 foundation stack.

## Prerequisites

- Docker Desktop/daemon with Compose v2.
- Python 3.12 + `uv`.
- A local `.env` created from `.env.example`. Never commit `.env`; local
  placeholder credentials must be replaced for any shared environment.

## Bring up the pinned stack

```bash
cp .env.example .env
# edit .env with local-only credentials
docker compose up -d paradedb redis minio
docker compose ps
```

The ParadeDB healthcheck probes TCP (`pg_isready -h 127.0.0.1`) so it does not
report healthy during PostgreSQL's temporary init server. The pinned images are
recorded by digest in `compose.yaml`.

## Bootstrap roles, extensions, and schema

Bootstrap uses the Postgres superuser only for initial roles/extensions/schema;
the application never uses it. The script is idempotent and safe to rerun.

```bash
./scripts/bootstrap-db.sh
./scripts/bootstrap-db.sh   # idempotency check
uv --directory backend run alembic upgrade head
```

Role boundaries after bootstrap/migration:

| Role | Purpose | Key boundary |
|---|---|---|
| `rag_app` | API/worker runtime | non-superuser, non-owner, no BYPASSRLS; tenant-scoped RLS only |
| `rag_migrator` | Alembic schema owner | no app traffic; member of `rag_provision_owner` for partition-DDL migrations |
| `rag_provisioner` | admin CLI only | no direct table rights; EXECUTE on provisioning/invariant functions only |
| `rag_provision_owner` | non-login owner | owns SECURITY DEFINER functions plus `document_chunks`/`chunk_entities` for partition DDL; forced RLS applies |

`document_chunks`/`chunk_entities` ownership is transferred to
`rag_provision_owner` in migration `0002` because PostgreSQL partition DDL needs
parent table ownership. `rag_migrator` retains migration privileges through
membership.

## Verify

```bash
./scripts/check.sh
./scripts/integration-tests.sh --slice foundation --test smoke
./scripts/run-gates.sh --slice foundation
```

The full gate writes `evidence/YYYY-MM-DD-foundation-gates.md` with command
results, commit, pinned image digest, and redacted output excerpts. Raw CI logs
remain CI artifacts. Never place credentials in evidence.

## Recovery pointer

Backup/restore is operations-owned and is currently documented as a stub in
`docs/runbooks/recovery.md`; scheduling must be supplied by the deployment
environment before production use.
