import json, os, pathlib, psycopg

BASE = os.environ.get("PGDSN", "host=/var/run/postgresql port=5544 user=postgres")
RESULTS = pathlib.Path(__file__).resolve().parent.parent / "results"
RESULTS.mkdir(exist_ok=True)

def connect(dbname="postgres", autocommit=True, **kw):
    c = psycopg.connect(f"{BASE} dbname={dbname}", autocommit=autocommit, **kw)
    # Custom plans only. With auto-prepare, a generic plan cached from one GUC state (e.g. the exact-kNN baseline
    # with enable_indexscan=off) is silently reused for later queries and corrupts recall measurements.
    c.prepare_threshold = None
    return c

def recreate_db(name):
    with connect() as c:
        c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        c.execute(f"CREATE DATABASE {name} ENCODING 'UTF8' TEMPLATE template0")

def write_json(name, obj):
    p = RESULTS / name
    p.write_text(json.dumps(obj, indent=2, default=str))
    return p

def pct(xs, q):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * q / 100
    f, c = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)
