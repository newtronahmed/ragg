# Foundation Checkpoint 1 evidence

- Date (UTC): 2026-12-15
- Git commit: none (repository has no commits yet)
- Slice: foundation
- Status: Tasks 01-05 verified; checkpoint awaiting human review.

## Task 01 - backend scaffold

```text
$ uv --directory backend sync
Resolved 45 packages in 19ms
Checked 43 packages in 11ms
$ uv --directory backend run ruff format --check .
2 files already formatted
$ uv --directory backend run ruff check .
All checks passed!
$ uv --directory backend run mypy app
Success: no issues found in 1 source file
$ uv --directory backend run pytest tests/unit -q
1 passed in 0.00s
```

## Task 02 - repository hygiene

```text
bootstrap-db.sh syntax OK
spike-paradedb.sh syntax OK
placeholder dirs present: docs/runbooks tests/fixtures evidence web
./scripts/bootstrap-db.sh --help -> prints usage only, exit 0
./scripts/bootstrap-db.sh --bad-arg -> exit 2
.gitignore covers .env, .DS_Store, caches, venv, node_modules, .next; uv.lock not ignored
.env.example lists variable names and local-only placeholders only
```

## Task 03 - Compose stack pinning

```text
$ docker compose config --quiet
exit 0
$ docker compose up -d paradedb redis minio
Container ragg-paradedb-1 Started
Container ragg-redis-1 Started
Container ragg-minio-1 Started
$ docker compose ps
ragg-minio-1     ... Up (healthy)  127.0.0.1:59000->9000/tcp, 127.0.0.1:59001->9001/tcp
ragg-paradedb-1  ... Up (healthy)  127.0.0.1:55432->5432/tcp
ragg-redis-1     ... Up (healthy)  127.0.0.1:56379->6379/tcp
```

Docker had initially failed with containerd socket refused; after human-approved
Docker Desktop restart, pulls and stack startup succeeded. MinIO image source is
approved and documented in `evidence/foundation-stack-notes.md`.

## Task 04 - bootstrap script

```text
$ ./scripts/bootstrap-db.sh   (first run)
NOTICE: extension "vector" already exists, skipping
NOTICE: extension "pg_search" already exists, skipping
CREATE EXTENSION / CREATE EXTENSION
CREATE ROLE / ALTER ROLE (rag_app, rag_migrator, rag_provisioner, rag_provision_owner)
ALTER SCHEMA / GRANT ...
bootstrap-db: extensions and roles ensured

$ ./scripts/bootstrap-db.sh   (second run, idempotent)
role "rag_migrator" has already been granted membership in role "rag_provision_owner" ...
bootstrap-db: extensions and roles ensured

$ psql role query
 rag_app             | login t | super f | bypassrls f | createdb f | createrole f
 rag_migrator        | login t | super f | bypassrls f | createdb f | createrole f
 rag_provision_owner | login f | super f | bypassrls f | createdb f | createrole f
 rag_provisioner     | login t | super f | bypassrls f | createdb f | createrole f

$ psql extension query
 pg_search | 0.24.1
 vector    | 0.8.2
```

## Task 05 - ParadeDB 0.24.1 spike

```text
$ ./scripts/spike-paradedb.sh
exit 0
Pinned ParadeDB image: paradedb/paradedb:0.24.1-pg16@sha256:21518b4005ad4111bdd41a6687ef37ca2abc363d7af30e700900ad6b8cb33e1e
PostgreSQL 16.14 (Debian 16.14-1.pgdg13+1) on aarch64-unknown-linux-gnu
pg_search 0.24.1; vector 0.8.2
Parent BM25 queries with ||| and @@@ returned expected tenant A row, score 0.28768212
EXPLAIN: ParadeDB Base Scan on spike_chunks_t_a only, Index spike_chunks_t_a_id_content_idx, tenant_a heap filter
Vector EXPLAIN: only spike_chunks_t_a partition; tiny-row planner chose bitmap scan + sort, not HNSW (recall gate owns real HNSW measurement)
```

Full observed SQL behavior and consequence in
`evidence/foundation-paradedb-spike.md`. Key discovery: parent BM25 index
declaration auto-attaches child BM25 indexes for existing/future partitions;
creating a manual second child BM25 index errors; parent queries prune to the
target child and use it. Specs and DECISIONS were updated accordingly.

## Pinned images recorded

- ParadeDB: `paradedb/paradedb:0.24.1-pg16@sha256:21518b4005ad4111bdd41a6687ef37ca2abc363d7af30e700900ad6b8cb33e1e`
- Redis: `redis:7-alpine@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe`
- MinIO: `elestio/minio:latest@sha256:25348a257f1ece1b192f25f6cd9854618fa86422ac87b494b5d4e629c556d4bd` (approved)

## Review

GLM-5.3-Flash reviewer subagent review recorded in
`docs/reviews/foundation-tasks-01-05.md`; findings addressed; re-review pending
after final evidence update.
