"""Step 3: ablation dense / BM25 / RRF / RRF+rerank on LABELLED data, plus refusal-threshold derivation on a held-out split.
NOT RUN in the authoring sandbox: needs (1) ParadeDB with pg_search, (2) fastembed + reranker ONNX, (3) a labelled set.
Inputs (JSONL), e.g. from CUAD / FinanceBench converted by you:
  data/corpus.jsonl   {"id": "c1", "tenant_id": "t1", "text": "..."}                     (chunks already cut by the chunker under test)
  data/queries.jsonl  {"qid": "q1", "tenant_id": "t1", "text": "...", "relevant": ["c1","c7"]}   relevant=[] => unanswerable (needed for the threshold)
Env: RERANK_DIR (tokenizer.json + onnx/model_quantized.onnx), PGDSN, DB=eval.
Usage: python f_ablation.py ingest   |   python f_ablation.py run"""
import json, os, pathlib, sys
import numpy as np
from common import connect, recreate_db, write_json
from metrics import evaluate, rrf, split_dev_heldout, derive_threshold, apply_threshold
DATA = pathlib.Path(__file__).resolve().parent.parent / "data"; DB = os.environ.get("DB", "eval")
vt = lambda v: "[" + ",".join(f"{float(x):.6g}" for x in v) + "]"
jl = lambda p: [json.loads(l) for l in open(DATA / p)]

def ingest():
    from fastembed import TextEmbedding
    recreate_db(DB); m = TextEmbedding("sentence-transformers/all-MiniLM-L6-v2"); rows = jl("corpus.jsonl")
    with connect(DB) as c:
        c.execute("CREATE EXTENSION vector"); c.execute("CREATE EXTENSION pg_search")
        c.execute("""CREATE TABLE public.document_chunks (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), ext_id text UNIQUE NOT NULL,
            tenant_id varchar(64) NOT NULL, document_id uuid NOT NULL DEFAULT gen_random_uuid(), document_name varchar(255) NOT NULL DEFAULT 'doc',
            page_number int NOT NULL DEFAULT 1, entities jsonb DEFAULT '{}', content text NOT NULL, embedding vector(384) NOT NULL)""")
        embs = list(m.embed([r["text"] for r in rows]))
        for r, e in zip(rows, embs):
            c.execute("INSERT INTO public.document_chunks (ext_id, tenant_id, content, embedding) VALUES (%s,%s,%s,%s::vector)", (r["id"], r["tenant_id"], r["text"], vt(e)))
        c.execute("CREATE INDEX idx_t ON public.document_chunks (tenant_id)")
        c.execute("CREATE INDEX idx_h ON public.document_chunks USING hnsw (embedding vector_cosine_ops) WITH (m=16, ef_construction=64)")
        c.execute("CREATE INDEX idx_chunks_bm25 ON public.document_chunks USING bm25 (id, (content::pdb.simple('stemmer=english')), (tenant_id::pdb.literal)) WITH (key_field='id')")
        c.execute("ANALYZE public.document_chunks")

class Reranker:
    def __init__(self):
        import onnxruntime as ort; from tokenizers import Tokenizer
        d = os.environ["RERANK_DIR"]; self.tok = Tokenizer.from_file(f"{d}/tokenizer.json"); self.tok.enable_truncation(max_length=512); self.tok.enable_padding()
        self.s = ort.InferenceSession(f"{d}/onnx/model_quantized.onnx", providers=["CPUExecutionProvider"]); self.names = [i.name for i in self.s.get_inputs()]
    def score(self, q, docs):
        enc = self.tok.encode_batch([(q, d) for d in docs])
        f = {"input_ids": np.array([e.ids for e in enc], dtype=np.int64), "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64)}
        if "token_type_ids" in self.names: f["token_type_ids"] = np.array([e.type_ids for e in enc], dtype=np.int64)
        return self.s.run(None, f)[0].reshape(-1)   # RAW logits; report sigmoid separately so the 0.35 threshold can be judged on both scales

def run():
    from fastembed import TextEmbedding
    emb = TextEmbedding("sentence-transformers/all-MiniLM-L6-v2"); rr = Reranker(); qs = jl("queries.jsonl"); runs = {k: {} for k in ("dense", "bm25", "rrf", "rrf+rerank")}; top = {}
    with connect(DB) as c:
        c.execute("SET hnsw.iterative_scan='relaxed_order'")
        for q in qs:
            qv = vt(list(emb.embed([q["text"]]))[0]); t = q["tenant_id"]
            dense = [r[0] for r in c.execute("SELECT ext_id FROM public.document_chunks WHERE tenant_id=%s ORDER BY embedding <=> %s::vector LIMIT 30", (t, qv))]
            bm = [r[0] for r in c.execute("SELECT ext_id FROM public.document_chunks WHERE content ||| %s AND tenant_id=%s ORDER BY pdb.score(id) DESC, id ASC LIMIT 30", (q["text"], t))]
            fused = rrf(dense, bm)[:25]
            texts = dict(c.execute("SELECT ext_id, content FROM public.document_chunks WHERE ext_id = ANY(%s)", (fused,)).fetchall()) if fused else {}
            sc = rr.score(q["text"], [texts[d] for d in fused]) if fused else np.array([])
            order = [fused[i] for i in np.argsort(-sc)] if len(sc) else []
            runs["dense"][q["qid"]], runs["bm25"][q["qid"]], runs["rrf"][q["qid"]], runs["rrf+rerank"][q["qid"]] = dense, bm, fused, order
            top[q["qid"]] = float(sc.max()) if len(sc) else float("-inf")
    qrels = {q["qid"]: set(q["relevant"]) for q in qs}; out = {"ablation": {name: evaluate(r, qrels) for name, r in runs.items()}}
    ids = [q["qid"] for q in qs]; dev, held = split_dev_heldout(ids)
    ans = lambda ids_: [bool(qrels[i]) for i in ids_]
    for scale, f in (("logit", lambda x: x), ("sigmoid", lambda x: 1 / (1 + np.exp(-x)))):
        d = derive_threshold([f(top[i]) for i in dev], ans(dev))
        out[f"threshold_{scale}"] = {"derived_on_dev": d, "held_out": apply_threshold(d["threshold"], [f(top[i]) for i in held], ans(held)) if d else None,
                                     "spec_value_0.35_on_held_out": apply_threshold(0.35, [f(top[i]) for i in held], ans(held))}
    write_json("f_ablation.json", out); print(json.dumps(out, indent=1))

if __name__ == "__main__":
    {"ingest": ingest, "run": run}[sys.argv[1]]()
