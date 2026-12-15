"""Does a prepared statement (psycopg auto-prepare after 5 runs; asyncpg/SQLAlchemy prepare by default) change the plan/results
for the spec's tenant-filtered vector query? Runs the SAME query 12x for one tenant, records rows returned and the plan class.
Uses hnsw.iterative_scan=off to show the spec-without-setting behaviour. Needs the 'recall' DB from b_hnsw_recall.py."""
import numpy as np
from common import connect, write_json
Q = "SELECT id FROM chunks_random WHERE tenant_id=%s ORDER BY embedding <=> %s::vector LIMIT 30"
vt = lambda v: "[" + ",".join(f"{x:.6g}" for x in v) + "]"

def main():
    rng = np.random.default_rng(11); out = []
    for label, thr in (("custom plans (prepare_threshold=None)", None), ("psycopg default (prepare after 5 runs)", 5)):
        with connect("recall") as c:
            c.prepare_threshold = thr
            c.execute("SET hnsw.iterative_scan='off'"); c.execute("SET hnsw.ef_search=40")
            for t in ("t_mid", "t_small"):
                seq = []
                for i in range(12):
                    v = rng.normal(size=384); v /= np.linalg.norm(v)
                    seq.append(len(c.execute(Q, (t, vt(v))).fetchall()))
                gp = c.execute("select name, generic_plans, custom_plans from pg_prepared_statements").fetchall()
                out.append({"mode": label, "tenant": t, "rows_per_execution": seq, "pg_prepared_statements": [list(x) for x in gp]})
                print(f"{label:42} {t:8} rows/exec={seq}  prepared={gp}")
    # Multi-tenant traffic: ONE statement text shared by all tenants (what a real app / SQLAlchemy+asyncpg does)
    for label, thr in (("custom plans (prepare_threshold=None)", None), ("psycopg default (prepare after 5 runs)", 5)):
        with connect("recall") as c:
            c.prepare_threshold = thr
            c.execute("SET hnsw.iterative_scan='off'"); c.execute("SET hnsw.ef_search=40")
            seq = {"t_big": [], "t_mid": [], "t_small": [], "t_tiny": []}
            for i in range(30):
                for t in seq:
                    v = rng.normal(size=384); v /= np.linalg.norm(v)
                    seq[t].append(len(c.execute(Q, (t, vt(v))).fetchall()))
            gp = c.execute("select name, generic_plans, custom_plans from pg_prepared_statements").fetchall()
            out.append({"mode": label + " / interleaved tenants", "rows_per_execution": seq, "pg_prepared_statements": [list(x) for x in gp]})
            print(f"\n{label} / interleaved tenants; prepared={gp}")
            for t, r in seq.items(): print(f"  {t:8} first10={r[:10]} last10={r[-10:]}")
    write_json("b2_prepared_flip.json", out)

if __name__ == "__main__":
    main()
