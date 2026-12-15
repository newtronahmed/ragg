"""(d) Per-stage latency under concurrency: embed | retrieve | rerank | Groq TTFT. Each stage is timed separately and skipped (with reason) if its prerequisite is absent.
  retrieve : needs a Postgres with table chunks_random (built by b_hnsw_recall.py) -- vector half only unless pg_search present.
  embed    : needs `fastembed` + model download (Hugging Face).
  rerank   : needs onnxruntime + RERANK_DIR (dir containing tokenizer.json and onnx/model_quantized.onnx) .
  groq     : needs GROQ_API_KEY + network.  Reports time to first *content* token AND first reasoning token.
Hardware is recorded in the output. Run on the TARGET hardware to make the numbers mean anything."""
import json, os, platform, threading, time, concurrent.futures as cf
import numpy as np
from common import connect, write_json, pct

CONC = [int(x) for x in os.environ.get("CONC", "1,4,8").split(",")]
REQS = int(os.environ.get("REQS", "200"))
vt = lambda v: "[" + ",".join(f"{x:.5g}" for x in v) + "]"
SQL = """WITH vector_search AS (SELECT id, tenant_id, document_name, page_number, entities, content,
  ROW_NUMBER() OVER (ORDER BY embedding <=> %s::vector ASC) AS rank FROM chunks_random WHERE tenant_id = %s
  ORDER BY embedding <=> %s::vector ASC LIMIT 30) SELECT id, content FROM vector_search"""

def hardware():
    cpu = next((l.split(":")[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name")), platform.processor())
    mem = int(next(l for l in open("/proc/meminfo") if l.startswith("MemTotal")).split()[1]) // 1024
    return {"cpu": cpu, "logical_cores": os.cpu_count(), "mem_mb": mem, "python": platform.python_version()}

def drive(fn, conc, n):
    lat = []; lock = threading.Lock(); t0 = time.perf_counter()
    def one(i):
        s = time.perf_counter(); fn(i); d = (time.perf_counter() - s) * 1000
        with lock: lat.append(d)
    with cf.ThreadPoolExecutor(conc) as ex: list(ex.map(one, range(n)))
    wall = time.perf_counter() - t0
    return {"conc": conc, "n": n, "p50_ms": pct(lat, 50), "p95_ms": pct(lat, 95), "p99_ms": pct(lat, 99), "throughput_rps": n / wall}

def bench_retrieve():
    rng = np.random.default_rng(2); qs = [vt(v / np.linalg.norm(v)) for v in rng.normal(size=(64, 384))]
    tenants = ["t_big", "t_mid", "t_small", "t_tiny"]; local = threading.local()
    def fn(i):
        if not hasattr(local, "c"):
            local.c = connect("recall"); local.c.execute("SET hnsw.iterative_scan='relaxed_order'"); local.c.execute("SET hnsw.ef_search=40")
        q = qs[i % 64]; local.c.execute(SQL, (q, tenants[i % 4], q)).fetchall()
    fn(0); return [drive(fn, c, REQS) for c in CONC]

def bench_embed():
    from fastembed import TextEmbedding
    m = TextEmbedding("sentence-transformers/all-MiniLM-L6-v2"); q = "What is the termination notice period under the master services agreement?"
    list(m.embed([q]))
    return [drive(lambda i: list(m.embed([q])), c, REQS) for c in CONC]

def bench_rerank():
    import onnxruntime as ort
    from tokenizers import Tokenizer
    d = os.environ["RERANK_DIR"]; tok = Tokenizer.from_file(f"{d}/tokenizer.json"); tok.enable_truncation(max_length=512); tok.enable_padding()
    with connect("recall") as c: docs = [r[0] for r in c.execute("select content from chunks_random limit 25").fetchall()]
    texts = os.environ.get("RERANK_TEXTS")  # optional JSON list of >=25 REAL chunk texts (the synthetic 'chunk N' rows are far shorter than real chunks)
    docs = json.loads(open(texts).read())[:25] if texts else docs
    out = []
    for threads in (1, 2, int(os.environ.get("ORT_THREADS", os.cpu_count()))):
        so = ort.SessionOptions(); so.intra_op_num_threads = threads
        s = ort.InferenceSession(f"{d}/onnx/model_quantized.onnx", so, providers=["CPUExecutionProvider"])
        enc = tok.encode_batch([("query text for latency test", x) for x in docs])
        feed = {"input_ids": np.array([e.ids for e in enc], dtype=np.int64), "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64)}
        if "token_type_ids" in [i.name for i in s.get_inputs()]: feed["token_type_ids"] = np.array([e.type_ids for e in enc], dtype=np.int64)
        s.run(None, feed)
        for c in CONC: out.append({"intra_op_threads": threads, "seq_len": feed["input_ids"].shape[1], **drive(lambda i: s.run(None, feed), c, max(REQS // 4, 20))})
    return out

def bench_groq():
    import httpx
    key = os.environ["GROQ_API_KEY"]; res = []
    for effort in ("low", "medium"):
        ttfc, ttfr, tot, ctoks = [], [], [], []
        for _ in range(int(os.environ.get("GROQ_N", "15"))):
            body = {"model": "openai/gpt-oss-20b", "stream": True, "temperature": 0, "reasoning_effort": effort, "max_completion_tokens": 1024,
                    "messages": [{"role": "system", "content": "Answer using ONLY the context. Cite as [Source 1]."},
                                 {"role": "user", "content": "Context Blocks:\n[Source 1]\nThe notice period is 30 days.\n\nUser Question: What is the notice period?"}]}
            s = time.perf_counter(); first_c = first_r = None; n = 0
            with httpx.stream("POST", "https://api.groq.com/openai/v1/chat/completions", headers={"Authorization": f"Bearer {key}"}, json=body, timeout=60) as r:
                for line in r.iter_lines():
                    if not line.startswith("data: ") or line.endswith("[DONE]"): continue
                    d = json.loads(line[6:])["choices"][0]["delta"]
                    if d.get("reasoning") and first_r is None: first_r = (time.perf_counter() - s) * 1000
                    if d.get("content"):
                        n += 1
                        if first_c is None: first_c = (time.perf_counter() - s) * 1000
            ttfc.append(first_c); ttfr.append(first_r); tot.append((time.perf_counter() - s) * 1000); ctoks.append(n)
        ok = [x for x in ttfc if x is not None]
        res.append({"reasoning_effort": effort, "n": len(ttfc), "empty_content_responses": sum(x is None for x in ttfc),
                    "ttft_content_p50_ms": pct(ok, 50) if ok else None, "ttft_content_p95_ms": pct(ok, 95) if ok else None,
                    "first_reasoning_p50_ms": pct([x for x in ttfr if x], 50) if any(ttfr) else None, "total_p50_ms": pct(tot, 50)})
    return res

def main():
    out = {"hardware": hardware(), "note": "client->Groq network path included in TTFT; server-side RTT depends on where you run this.", "stages": {}}
    for name, fn, need in (("retrieve", bench_retrieve, None), ("embed", bench_embed, None), ("rerank", bench_rerank, "RERANK_DIR"), ("groq_ttft", bench_groq, "GROQ_API_KEY")):
        if need and need not in os.environ: out["stages"][name] = {"skipped": f"env {need} not set"}; continue
        try: out["stages"][name] = fn()
        except Exception as e: out["stages"][name] = {"skipped": f"{type(e).__name__}: {str(e).splitlines()[0][:200]}"}
    write_json("d_bench.json", out); print(json.dumps(out, indent=1))

if __name__ == "__main__":
    main()
