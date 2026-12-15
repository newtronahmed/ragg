"""(a, vector half) EXPLAIN (ANALYZE, BUFFERS) of the spec's vector CTE vs a restructured form, per tenant size.
Tests the review claim 'ROW_NUMBER() in the same SELECT defeats HNSW ordering' instead of assuming it.
Requires the 'recall' DB built by b_hnsw_recall.py."""
import numpy as np, psycopg
from common import connect, write_json

TENANTS = ["t_big", "t_mid", "t_small", "t_tiny"]
SPEC = """WITH vector_search AS (SELECT id, tenant_id, document_name, page_number, entities, content,
  ROW_NUMBER() OVER (ORDER BY embedding <=> %(qv)s ASC) AS rank
  FROM {t} WHERE tenant_id = %(tenant)s ORDER BY embedding <=> %(qv)s ASC LIMIT 30) SELECT * FROM vector_search"""
FIXED = """WITH vector_search AS (SELECT id, ROW_NUMBER() OVER (ORDER BY dist) AS rnk FROM (
  SELECT id, embedding <=> CAST(%(qv)s AS vector) AS dist FROM {t} WHERE tenant_id = %(tenant)s
  ORDER BY embedding <=> CAST(%(qv)s AS vector) LIMIT 30) v) SELECT * FROM vector_search"""

def nodes(p, acc=None):
    acc = [] if acc is None else acc
    acc.append((p["Node Type"], p.get("Index Name")))
    for ch in p.get("Plans", []): nodes(ch, acc)
    return acc

def main():
    res = []
    with connect("recall") as c:
        cur = psycopg.ClientCursor(c)
        c.execute("SET hnsw.iterative_scan='off'")
        for table in ("chunks_random", "chunks_clustered"):
            for t in TENANTS:
                row = cur.execute(f"SELECT embedding::text FROM {table} WHERE tenant_id=%s LIMIT 1", (t,)).fetchone()[0]
                row = row.decode() if isinstance(row, (bytes, bytearray, memoryview)) else row
                for form, sql in (("spec_verbatim", SPEC), ("inner_limit_then_rank", FIXED)):
                    cur.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql.format(t=table), {"qv": row, "tenant": t})
                    plan = cur.fetchone()[0][0]; ns = nodes(plan["Plan"])
                    idx = [i for _, i in ns if i]
                    res.append({"table": table, "tenant": t, "form": form, "index_used": idx,
                                "uses_hnsw": any("hnsw" in i for i in idx), "exec_ms": plan["Execution Time"],
                                "shared_hit": plan["Plan"].get("Shared Hit Blocks"), "node_types": [n for n, _ in ns]})
    write_json("a2_vector_plan.json", res)
    for r in res: print(f"{r['table']:16}{r['tenant']:8}{r['form']:24} hnsw={r['uses_hnsw']!s:5} idx={r['index_used']} {r['exec_ms']:.1f}ms")

if __name__ == "__main__":
    main()
