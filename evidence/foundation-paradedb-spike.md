# Foundation ParadeDB 0.24.1 spike evidence

Date: 2026-12-15
Script: `scripts/spike-paradedb.sh`
Exit status: 0

## Pinned image and versions

- Image: `paradedb/paradedb:0.24.1-pg16@sha256:21518b4005ad4111bdd41a6687ef37ca2abc363d7af30e700900ad6b8cb33e1e`
- PostgreSQL observed: `PostgreSQL 16.14 (Debian 16.14-1.pgdg13+1) on aarch64-unknown-linux-gnu`
- `pg_search`: `0.24.1`
- `vector`: `0.8.2`

## Observed SQL behavior on LIST-partitioned table

Scratch schema: `spike_paradedb` (rerun drops/recreates; left for inspection).

1. Partitioned table `spike_chunks` with `PRIMARY KEY (tenant_id, id)` and
   `PARTITION BY LIST (tenant_id)`; child tables `spike_chunks_t_a`,
   `spike_chunks_t_b`; UUID default not needed for fixture.
2. Child-level unique constraint on `id` was added (`UNIQUE (id)`), satisfying
   `key_field = 'id'` for BM25 in the observed setup.
3. Per-partition HNSW indexes on `embedding vector_cosine_ops` created with
   `m=16, ef_construction=64`.
4. BM25 setup:
   - `CREATE INDEX spike_chunks_parent_bm25 ON spike_chunks USING bm25 (id, content) WITH (key_field = 'id');`
     succeeded on the partitioned parent.
   - ParadeDB **automatically created and attached** child BM25 indexes for
     existing partitions (`spike_chunks_t_a_id_content_idx`,
     `spike_chunks_t_b_id_content_idx`).
   - Manually creating a second child BM25 index failed:
     `ERROR: a relation may only have one 'USING bm25' index`.
   - In a separate check, creating a partition (`PARTITION OF`) **after** the
     parent BM25 declaration also automatically got an attached child BM25
     index, and a parent query worked and used it.
5. BM25 query operators tested on the parent and directly on the child:
   - `WHERE tenant_id = 'tenant_a' AND content ||| 'legal'` returned the
     expected tenant A row with `pdb.score(id) = 0.28768212`.
   - `WHERE tenant_id = 'tenant_a' AND content @@@ 'legal'` returned the same
     expected row with `pdb.score(id) = 0.28768212`.
   - Direct child queries with both operators returned the expected row.
   - Neither query returned tenant B's row.
6. `EXPLAIN (COSTS OFF)` for both parent BM25 queries showed:
   - `Custom Scan (ParadeDB Base Scan) on spike_chunks_t_a` only;
   - `Index: spike_chunks_t_a_id_content_idx`;
   - heap filter `tenant_id = 'tenant_a'`.
   This confirms partition pruning and attached child BM25 index use for
   parent-level queries.
7. Vector `EXPLAIN (COSTS OFF)` on the parent with explicit
   `WHERE tenant_id = 'tenant_a' ORDER BY embedding <=> vector LIMIT 5`
   scanned only `spike_chunks_t_a` (partition pruning observed). Because the
   table had one row per tenant, the planner chose a bitmap scan on the tenant
   primary key plus sort instead of the HNSW index. HNSW use/recall must be
   measured at realistic row counts by Gate 2, not assumed from this spike.

## Consequence recorded in specs/decisions

- `DECISIONS.md` §2.3/§3 and foundation specs/tasks were updated: create the
  BM25 index once on the partitioned parent; do not create manual child BM25
  indexes; provisioning creates the child HNSW index and relies on the attached
  child BM25 index created by the parent declaration.
