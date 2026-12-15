"""Reproduce the spec controller's exact DB call: SQLAlchemy text() + asyncpg, params {tenant_id, query_vector: str(list)}.
Records whether the vector CTE executes, or the error."""
import asyncio, json
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from common import write_json
URL = "postgresql+asyncpg://postgres@/recall?host=/var/run/postgresql&port=5544"
SQL = text("""WITH vector_search AS (SELECT id, tenant_id, document_name, page_number, entities, content,
  ROW_NUMBER() OVER (ORDER BY embedding <=> :query_vector ASC) AS rank
  FROM chunks_random WHERE tenant_id = :tenant_id ORDER BY embedding <=> :query_vector ASC LIMIT 30) SELECT count(*) FROM vector_search""")

async def main():
    eng = create_async_engine(URL, pool_size=2); out = {}
    qv = [0.01] * 384
    for label, val in (("spec: str(list)", str(qv)), ("python list", qv)):
        try:
            async with eng.connect() as c:
                r = await c.execute(SQL, {"tenant_id": "t_big", "query_vector": val}); out[label] = {"ok": True, "rows": r.scalar()}
        except Exception as e:
            out[label] = {"ok": False, "error": f"{type(e).__name__}: {str(e).splitlines()[0][:200]}"}
    write_json("a3_asyncpg_cast.json", out); print(json.dumps(out, indent=1))
asyncio.run(main())
