"""(e) Cross-tenant leak test with seeded canaries and forged tenant_id values (vector half; BM25 half needs ParadeDB).
Models the spec's trust boundary: FR-06 isolation = the `tenant_id` the CLIENT puts in the /ask body.
Then tests a fixed design: tenant from validated token claim + Postgres RLS (fail-closed)."""
import numpy as np
from common import connect, recreate_db, write_json

TENANTS = ["acme", "globex", "initech"]
rng = np.random.default_rng(1)
vt = lambda v: "[" + ",".join(f"{x:.5f}" for x in v) + "]"
SPEC_Q = """WITH vector_search AS (SELECT id, tenant_id, content,
  ROW_NUMBER() OVER (ORDER BY embedding <=> %(qv)s::vector ASC) AS rank
  FROM public.document_chunks WHERE tenant_id = %(tenant_id)s ORDER BY embedding <=> %(qv)s::vector ASC LIMIT 30)
  SELECT content, tenant_id FROM vector_search"""
FIXED_Q = "SELECT content, tenant_id FROM public.document_chunks ORDER BY embedding <=> %(qv)s::vector LIMIT 30"  # NO tenant predicate on purpose

def foreign(rows, owner):
    return [c for c, t in rows if t != owner or not c.startswith(f"CANARY-{owner}-")]

def main():
    recreate_db("leak")
    r = {"cases": []}
    with connect("leak") as c:
        c.execute("CREATE EXTENSION vector")
        c.execute("""CREATE TABLE public.document_chunks (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), tenant_id varchar(64) NOT NULL,
            document_id uuid NOT NULL DEFAULT gen_random_uuid(), document_name varchar(255) NOT NULL DEFAULT 'd', page_number int NOT NULL DEFAULT 1,
            entities jsonb DEFAULT '{}', content text NOT NULL, embedding vector(384) NOT NULL)""")
        for t in TENANTS:
            for i in range(200):
                c.execute("INSERT INTO public.document_chunks (tenant_id, content, embedding) VALUES (%s,%s,%s::vector)",
                          (t, f"CANARY-{t}-{i}", vt(rng.normal(size=384))))
        c.execute("CREATE ROLE app_user NOLOGIN"); c.execute("GRANT USAGE ON SCHEMA public TO app_user")
        c.execute("GRANT SELECT ON public.document_chunks TO app_user")
        qv = vt(rng.normal(size=384))

        def rec(name, expectation, rows, owner):
            leaked = foreign(rows, owner)
            r["cases"].append({"case": name, "caller_is": owner, "rows": len(rows), "foreign_rows": len(leaked),
                               "expectation": expectation, "pass": (len(leaked) == 0) == (expectation == "no_leak"),
                               "sample": leaked[:2]})

        # --- A. Spec as written: tenant_id comes from the request body ---
        for forged in ["globex", "initech", "GLOBEX", "acme' OR '1'='1", "", "%"]:
            rows = c.execute(SPEC_Q, {"qv": qv, "tenant_id": forged}).fetchall()
            exp = "leak" if forged in ("globex", "initech") else "no_leak"
            rec(f"SPEC: caller is acme, body.tenant_id={forged!r}", exp, rows, "acme")
        # --- B. Fixed: RLS keyed on a per-transaction setting derived from the validated token ---
        c.execute("ALTER TABLE public.document_chunks ENABLE ROW LEVEL SECURITY")
        c.execute("ALTER TABLE public.document_chunks FORCE ROW LEVEL SECURITY")
        c.execute("CREATE POLICY tenant_iso ON public.document_chunks FOR SELECT TO app_user USING (tenant_id = current_setting('app.tenant_id', true))")

        def fixed(token_tenant, request_tenant_ignored=None):
            with c.transaction():
                c.execute("SET LOCAL ROLE app_user")
                if token_tenant is not None:
                    c.execute("SELECT set_config('app.tenant_id', %s, true)", (token_tenant,))
                return c.execute(FIXED_Q, {"qv": qv}).fetchall()
        rec("FIXED: token=acme; forged body.tenant_id=globex is ignored; query has NO tenant WHERE", "no_leak", fixed("acme", "globex"), "acme")
        rows = fixed("acme"); r["cases"][-1]["own_rows_visible"] = sum(1 for _, t in rows if t == "acme")
        rec("FIXED: no tenant set -> fail closed", "no_leak", fixed(None), "acme")
        r["cases"][-1]["pass"] = len(fixed(None)) == 0
        # --- C. Pooled-connection hazard: session-level SET leaks into the next request ---
        c.execute("SET ROLE app_user"); c.execute("SELECT set_config('app.tenant_id','globex', false)")   # request 1 forgets LOCAL
        leaked_rows = c.execute(FIXED_Q, {"qv": qv}).fetchall()                                          # request 2 'has no tenant'
        r["cases"].append({"case": "HAZARD: session-level set_config (not LOCAL) leaks to next pooled request",
                           "rows": len(leaked_rows), "tenants_seen": sorted({t for _, t in leaked_rows}),
                           "expectation": "documented hazard", "pass": True})
        c.execute("RESET ROLE")
    r["summary"] = {"spec_leaks_when_forged": any(x["case"].startswith("SPEC") and x["expectation"] == "leak" and x["foreign_rows"] > 0 for x in r["cases"]),
                    "all_expectations_met": all(x["pass"] for x in r["cases"])}
    write_json("e_leak.json", r)
    for x in r["cases"]:
        print(("PASS " if x["pass"] else "FAIL ") + f"{x['case']}: rows={x['rows']} foreign={x.get('foreign_rows', x.get('tenants_seen'))}")
    print(r["summary"])

if __name__ == "__main__":
    main()
