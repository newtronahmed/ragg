"""(b) HNSW recall vs exact kNN, per tenant size, with/without iterative scan.
Builds the spec's exact table + HNSW index (m=16, ef_construction=64, vector_cosine_ops) on synthetic
clustered unit vectors. SYNTHETIC GEOMETRY: absolute recall numbers do not transfer to real embeddings;
the *pattern* (starvation / recall loss under selective filters) is what this establishes.
Regimes: 'random' = tenant independent of geometry (hard case); 'clustered' = tenant owns contiguous clusters."""
import sys, time, uuid, numpy as np
from common import connect, recreate_db, write_json, pct

D, N = 384, int(sys.argv[1]) if len(sys.argv) > 1 else 60_000
K = 30                       # spec's per-branch candidate count (LIMIT 30)
NQ = 40                      # queries per tenant
SIZES = {"t_big": N // 2, "t_mid": N // 20, "t_small": N // 200, "t_tiny": max(N // 2000, 20)}
rng = np.random.default_rng(7)

def vectors(n, k=300):
    centers = rng.normal(size=(k, D))
    assign = rng.integers(0, k, n)
    x = centers[assign] + 0.8 * rng.normal(size=(n, D))
    x /= np.linalg.norm(x, axis=1, keepdims=True)
    return x.astype(np.float32), assign

def tenant_labels(assign, regime):
    n = len(assign)
    labels = np.empty(n, dtype=object)
    order = np.arange(n) if regime == "random" else np.argsort(assign, kind="stable")
    if regime == "random":
        order = rng.permutation(n)
    pos = 0
    for t, sz in SIZES.items():
        labels[order[pos:pos + sz]] = t; pos += sz
    rest = order[pos:]
    for i, idx in enumerate(np.array_split(rest, 60)):
        labels[idx] = f"o_{i:03d}"
    return labels

def vec_text(row):
    return "[" + ",".join(f"{v:.6g}" for v in row) + "]"

def load(conn, table, x, labels):
    conn.execute(f"""CREATE TABLE {table} (
        id UUID PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id VARCHAR(64) NOT NULL,
        document_id UUID NOT NULL, document_name VARCHAR(255) NOT NULL, page_number INT NOT NULL,
        entities JSONB DEFAULT '{{}}'::jsonb, content TEXT NOT NULL, embedding vector({D}) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP)""")
    doc = str(uuid.uuid4())
    with conn.cursor().copy(f"COPY {table} (tenant_id, document_id, document_name, page_number, content, embedding) FROM STDIN") as cp:
        for i in range(len(x)):
            cp.write_row((labels[i], doc, "d.pdf", 1, f"chunk {i}", vec_text(x[i])))
    conn.execute(f"CREATE INDEX idx_{table}_tenant ON {table} (tenant_id)")
    t0 = time.time()
    conn.execute("SET maintenance_work_mem='1GB'")
    conn.execute(f"CREATE INDEX idx_{table}_hnsw ON {table} USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)")
    conn.execute(f"ANALYZE {table}")
    return time.time() - t0

def knn(conn, table, tenant, q, k, exact=False):
    with conn.transaction():
        if exact:
            conn.execute("SET LOCAL enable_indexscan=off"); conn.execute("SET LOCAL enable_bitmapscan=off")
        rows = conn.execute(f"SELECT id FROM {table} WHERE tenant_id=%s ORDER BY embedding <=> %s::vector LIMIT %s",
                            (tenant, vec_text(q), k)).fetchall()
    return [r[0] for r in rows]

def uses_hnsw(conn, table, tenant, q):
    plan = conn.execute(f"EXPLAIN (FORMAT JSON) SELECT id FROM {table} WHERE tenant_id=%s ORDER BY embedding <=> %s::vector LIMIT {K}",
                        (tenant, vec_text(q))).fetchone()[0]
    return "hnsw" in str(plan)

def main():
    recreate_db("recall")
    out = {"N": N, "D": D, "K": K, "queries_per_tenant": NQ, "sizes": SIZES, "regimes": {}}
    with connect("recall") as conn:
        conn.execute("create extension if not exists vector")
        out["pgvector"] = conn.execute("select extversion from pg_extension where extname='vector'").fetchone()[0]
        out["pg"] = conn.execute("show server_version").fetchone()[0]
        x, assign = vectors(N)
        for regime in ("random", "clustered"):
            table = f"chunks_{regime}"
            labels = tenant_labels(assign, regime)
            build = load(conn, table, x, labels)
            print(f"[{regime}] loaded+indexed in {build:.0f}s", flush=True)
            res = {"hnsw_build_s": build, "phases": {}}
            qs = {}
            exact = {}
            for t in SIZES:
                idx = np.flatnonzero(labels == t)
                pick = rng.choice(idx, size=min(NQ, len(idx)), replace=False)
                q = x[pick] + 0.3 * rng.normal(size=(len(pick), D)).astype(np.float32) / np.sqrt(D)
                q /= np.linalg.norm(q, axis=1, keepdims=True)
                qs[t] = q
                exact[t] = [knn(conn, table, t, qi, K, exact=True) for qi in q]
            for phase in ("planner_as_spec", "forced_hnsw"):
                if phase == "forced_hnsw":
                    conn.execute(f"DROP INDEX idx_{table}_tenant")
                    conn.execute("SET enable_seqscan=off")
                rows = []
                for mode in ("off", "relaxed_order", "strict_order"):
                    for ef in (40, 100):
                        conn.execute(f"SET hnsw.iterative_scan='{mode}'"); conn.execute(f"SET hnsw.ef_search={ef}")
                        for t in SIZES:
                            rec, got, lat = [], [], []
                            for qi, ex in zip(qs[t], exact[t]):
                                t0 = time.perf_counter(); r = knn(conn, table, t, qi, K); lat.append((time.perf_counter() - t0) * 1000)
                                rec.append(len(set(r) & set(ex)) / max(len(ex), 1)); got.append(len(r))
                            rows.append({"iterative_scan": mode, "ef_search": ef, "tenant": t, "tenant_rows": SIZES[t],
                                         "selectivity": SIZES[t] / N, "recall@30": float(np.mean(rec)),
                                         "mean_rows_returned": float(np.mean(got)), "exact_rows": len(exact[t][0]),
                                         "uses_hnsw": uses_hnsw(conn, table, t, qs[t][0]),
                                         "lat_p50_ms": pct(lat, 50), "lat_p95_ms": pct(lat, 95)})
                res["phases"][phase] = rows
                conn.execute("RESET enable_seqscan")
            conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_tenant ON {table} (tenant_id)")
            out["regimes"][regime] = res
    p = write_json("b_hnsw_recall.json", out)
    for regime, res in out["regimes"].items():
        for phase, rows in res["phases"].items():
            print(f"\n== {regime} / {phase} ==")
            print(f"{'iter':14}{'ef':>4} {'tenant':8}{'rows':>7}{'recall':>8}{'got':>6}{'hnsw':>6}{'p50ms':>8}{'p95ms':>8}")
            for r in rows:
                print(f"{r['iterative_scan']:14}{r['ef_search']:>4} {r['tenant']:8}{r['tenant_rows']:>7}{r['recall@30']:>8.3f}{r['mean_rows_returned']:>6.1f}{str(r['uses_hnsw']):>6}{r['lat_p50_ms']:>8.1f}{r['lat_p95_ms']:>8.1f}")
    print("\nwrote", p)

if __name__ == "__main__":
    main()
