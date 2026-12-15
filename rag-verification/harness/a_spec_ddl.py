"""(a) Load the spec DDL + RRF query VERBATIM; report each failure; static-check against pinned ParadeDB source.
Env: PARADEDB_SRC=<path to checkout at the pinned tag> for the static source checks."""
import json, os, pathlib, re
from common import connect, recreate_db, write_json
SQL = pathlib.Path(__file__).resolve().parent.parent / "sql"

def stmts(text):
    text = "\n".join(l for l in text.splitlines() if not l.strip().startswith("--"))
    return [s.strip() for s in re.split(r";\s*\n", text + "\n") if s.strip()]

def static_checks(src):
    out = {}
    lit = "{content: {tokenizer: {type: \"en_stem\"}}}"
    try: json.loads(lit); out["text_fields_literal_is_valid_json"] = True
    except Exception as e: out["text_fields_literal_is_valid_json"] = f"NO: {e}"
    if not src: out["source"] = "PARADEDB_SRC not set: source checks skipped (unverified)"; return out
    root = pathlib.Path(src); rs = "\n".join(p.read_text(errors="ignore") for p in (root / "pg_search/src").rglob("*.rs"))
    tok = (root / "tokenizers/src/manager.rs").read_text(errors="ignore")
    ctl = (root / "pg_search/pg_search.control").read_text()
    out.update({
        "extension_schema_in_control_file": re.search(r"schema\s*=\s*(\w+)", ctl).group(1),
        "pg_extern_create_bm25_defined": bool(re.search(r"fn create_bm25\s*\(", rs)),
        "tokenizer_en_stem_registered": '"en_stem"' in tok,
        "tokenizer_names_registered": sorted(set(re.findall(r'^\s*"([a-z_]+)"\s*=>', tok, re.M))),
        "operator_@@_defined": bool(re.search(r'"@@"\s*[|=>]', rs)),
        "operators_defined": sorted(set(re.findall(r'"(@@@|\|\|\||&&&|===|###)"', rs))),
        "pdb_score_defined": "pdb.score" in rs,
        "source_describe": os.popen(f"git -C {root} describe --tags 2>/dev/null").read().strip(),
    })
    return out

def run(db, text, label, params=None):
    res = []
    with connect(db) as c:
        for s in stmts(text):
            head = " ".join(s.split())[:90]
            try:
                c.execute(s, params) if params else c.execute(s)
                res.append({"stmt": head, "ok": True})
            except Exception as e:
                res.append({"stmt": head, "ok": False, "sqlstate": getattr(e, "sqlstate", None), "error": str(e).splitlines()[0]})
    return res

def main():
    recreate_db("spec_a")
    ddl = run("spec_a", (SQL / "spec_verbatim_ddl.sql").read_text(), "ddl")
    # RRF verbatim: convert :name -> %(name)s ; supply plausible parameters
    q = re.sub(r"(?<!:):([a-z_]+)", r"%(\1)s", (SQL / "spec_verbatim_rrf.sql").read_text())
    qv = "[" + ",".join(["0.01"] * 384) + "]"
    rrf = []
    with connect("spec_a") as c:
        try:
            c.execute(q, {"query_vector": qv, "tenant_id": "t1", "sanitized_query": "x"}); rrf.append({"stmt": "RRF verbatim", "ok": True})
        except Exception as e:
            rrf.append({"stmt": "RRF verbatim", "ok": False, "sqlstate": getattr(e, "sqlstate", None), "error": str(e).splitlines()[0]})
    out = {"ddl_verbatim": ddl, "rrf_verbatim": rrf, "static": static_checks(os.environ.get("PARADEDB_SRC")),
           "env_note": "If pg_search is not installed, DDL step 2 fails for ENVIRONMENT reasons; later BM25 failures are then inconclusive at runtime. Static checks against the pinned source are the evidence."}
    write_json("a_spec_ddl.json", out)
    print(json.dumps(out, indent=1)[:6000])

if __name__ == "__main__":
    main()
