#!/usr/bin/env bash
# Foundation spike against the pinned ParadeDB 0.24.1 (PG16) image.
# Verifies partitioned table DDL, HNSW, BM25 index creation on a partition,
# documented BM25 query syntax, and EXPLAIN partition pruning/index use.
# Uses a scratch schema and leaves it in place for inspection; rerun drops and
# recreates the scratch schema. Never run against production data.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

: "${POSTGRES_DB:?set POSTGRES_DB}"
: "${POSTGRES_ADMIN_USER:?set POSTGRES_ADMIN_USER}"

compose=(docker compose -f "$ROOT_DIR/compose.yaml")
"${compose[@]}" exec -T paradedb true >/dev/null 2>&1 || {
  echo "spike-paradedb: paradedb service is not running; start the stack first" >&2
  exit 1
}

echo "Pinned ParadeDB image: paradedb/paradedb:0.24.1-pg16@sha256:21518b4005ad4111bdd41a6687ef37ca2abc363d7af30e700900ad6b8cb33e1e"

"${compose[@]}" exec -T paradedb psql \
  -v ON_ERROR_STOP=1 \
  -U "$POSTGRES_ADMIN_USER" \
  -d "$POSTGRES_DB" <<'SQL'
DROP SCHEMA IF EXISTS spike_paradedb CASCADE;
CREATE SCHEMA spike_paradedb;
SET search_path TO spike_paradedb, public;

-- Partitioned table shape mirroring document_chunks (tenant LIST partitioning).
CREATE TABLE spike_chunks (
    id UUID NOT NULL,
    tenant_id TEXT NOT NULL,
    content TEXT NOT NULL,
    embedding vector(384) NOT NULL,
    PRIMARY KEY (tenant_id, id)
) PARTITION BY LIST (tenant_id);

CREATE TABLE spike_chunks_t_a PARTITION OF spike_chunks FOR VALUES IN ('tenant_a');
CREATE TABLE spike_chunks_t_b PARTITION OF spike_chunks FOR VALUES IN ('tenant_b');

-- BM25 key_field requires a unique column on the index relation. Test whether a
-- partition-level unique index on id satisfies it despite composite parent PK.
ALTER TABLE spike_chunks_t_a ADD CONSTRAINT spike_chunks_t_a_id_unique UNIQUE (id);
ALTER TABLE spike_chunks_t_b ADD CONSTRAINT spike_chunks_t_b_id_unique UNIQUE (id);

CREATE INDEX spike_chunks_t_a_embedding_hnsw ON spike_chunks_t_a
USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);
CREATE INDEX spike_chunks_t_b_embedding_hnsw ON spike_chunks_t_b
USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);

-- Documented ParadeDB 0.24.x index syntax: key_field is mandatory and first.
-- Observed behavior on 0.24.1 with LIST partitions: create the BM25 index once
-- on the partitioned parent. ParadeDB automatically creates attached child
-- BM25 indexes for existing and future partitions; creating a second child
-- BM25 index manually errors with "a relation may only have one USING bm25
-- index". Parent queries prune to the child and use the child's attached index.
CREATE INDEX spike_chunks_parent_bm25 ON spike_chunks
USING bm25 (id, content)
WITH (key_field = 'id');

INSERT INTO spike_chunks (id, tenant_id, content, embedding) VALUES
  ('11111111-1111-1111-1111-111111111111', 'tenant_a',
   'tenant a legal contract SKU 1234 payment terms net thirty',
   array_fill(0.01::real, ARRAY[384])::vector),
  ('22222222-2222-2222-2222-222222222222', 'tenant_b',
   'tenant b invoice schedule SKU 5678 delivery terms',
   array_fill(0.01::real, ARRAY[384])::vector);

-- Documented ParadeDB operators and score function smoke tests.
SELECT 'bm25_parent_pruned_any' AS check_name, id, content, pdb.score(id) AS score
FROM spike_chunks
WHERE tenant_id = 'tenant_a'
  AND content ||| 'legal'
ORDER BY pdb.score(id) DESC
LIMIT 5;

SELECT 'bm25_parent_pruned_at_at_at' AS check_name, id, content, pdb.score(id) AS score
FROM spike_chunks
WHERE tenant_id = 'tenant_a'
  AND content @@@ 'legal'
ORDER BY pdb.score(id) DESC
LIMIT 5;

SELECT 'bm25_partition_direct_any' AS check_name, id, content, pdb.score(id) AS score
FROM spike_chunks_t_a
WHERE content ||| 'legal'
ORDER BY pdb.score(id) DESC
LIMIT 5;

SELECT 'bm25_partition_direct_at_at_at' AS check_name, id, content, pdb.score(id) AS score
FROM spike_chunks_t_a
WHERE content @@@ 'legal'
ORDER BY pdb.score(id) DESC
LIMIT 5;

EXPLAIN (COSTS OFF)
SELECT id, pdb.score(id)
FROM spike_chunks
WHERE tenant_id = 'tenant_a'
  AND content ||| 'legal'
ORDER BY pdb.score(id) DESC
LIMIT 5;

EXPLAIN (COSTS OFF)
SELECT id, pdb.score(id)
FROM spike_chunks
WHERE tenant_id = 'tenant_a'
  AND content @@@ 'legal'
ORDER BY pdb.score(id) DESC
LIMIT 5;

EXPLAIN (COSTS OFF)
SELECT id
FROM spike_chunks
WHERE tenant_id = 'tenant_a'
ORDER BY embedding <=> array_fill(0.01::real, ARRAY[384])::vector
LIMIT 5;

SELECT version() AS postgres_version;
SELECT extname, extversion FROM pg_extension WHERE extname IN ('vector', 'pg_search') ORDER BY extname;
SQL
