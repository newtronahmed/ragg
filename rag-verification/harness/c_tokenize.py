"""(c) Chunk-to-token budget at 250/300/350 words for the two models in the spec.
Two modes:
  EXACT   - real tokenizers (tokenizers lib) for sentence-transformers/all-MiniLM-L6-v2 and Xenova/ms-marco-MiniLM-L-6-v2.
            Needs Hugging Face reachable (or HF_HOME pre-populated). Reports truncation rates.
  BOUND   - always runs. BERT pre-tokenisation (whitespace + punctuation split) yields a number of pre-tokens P; every pre-token
            becomes >= 1 WordPiece, so tokens >= P (+2 specials). A chunk whose LOWER BOUND already exceeds a limit is *certainly*
            truncated. It cannot prove a chunk fits.
Corpus: CORPUS_DIR (your real documents, *.txt) else /usr/share/common-licenses (real legal prose, STAND-IN: no numbers/tables/finance)."""
import os, pathlib, re, unicodedata
import numpy as np
from common import write_json

LIMITS = {"embedder(all-MiniLM-L6-v2) truncation": 256, "reranker(ms-marco) max_length": 512}
QUERY_PREFIX = 20     # assume a ~20 token query is paired with each chunk for the reranker (ms-marco pair input)

def is_punct(ch):
    cp = ord(ch)
    if 33 <= cp <= 47 or 58 <= cp <= 64 or 91 <= cp <= 96 or 123 <= cp <= 126: return True
    return unicodedata.category(ch).startswith("P")

def pretokens(text):
    n = 0
    for w in text.lower().split():
        n += len(re.findall(r"[^\W_]+|[^\w\s]|_", w)) if any(is_punct(c) for c in w) else 1
    return n

def chunks(text, words):
    toks = text.split()
    return [" ".join(toks[i:i + words]) for i in range(0, max(len(toks) - words + 1, 1), words // 2) if len(toks[i:i + words]) >= words * 0.9]

def corpus():
    d = pathlib.Path(os.environ.get("CORPUS_DIR", "/usr/share/common-licenses"))
    files = [p for p in d.rglob("*") if p.is_file() and not p.is_symlink()]
    return d, "\n\n".join(p.read_text(errors="ignore") for p in files), len(files)

def exact_tokenizers():
    try:
        from tokenizers import Tokenizer
        return {"embedder": Tokenizer.from_pretrained("sentence-transformers/all-MiniLM-L6-v2"),
                "reranker": Tokenizer.from_pretrained("Xenova/ms-marco-MiniLM-L-6-v2")}
    except Exception as e:
        return str(e).splitlines()[0][:160]

def main():
    d, text, nfiles = corpus(); tk = exact_tokenizers()
    out = {"corpus": str(d), "files": nfiles, "total_words": len(text.split()),
           "corpus_is_standin": "CORPUS_DIR" not in os.environ, "exact_mode": tk if isinstance(tk, str) else "available", "by_chunk_words": {}}
    for w in (250, 300, 350):
        cs = chunks(text, w); lb = np.array([pretokens(c) + 2 for c in cs])
        row = {"chunks": len(cs), "lower_bound_tokens_p50": float(np.percentile(lb, 50)), "lower_bound_tokens_p95": float(np.percentile(lb, 95)),
               "lower_bound_tokens_per_word_mean": float((lb / w).mean()),
               "certainly_truncated_by_embedder(LB>256)": float((lb > 256).mean()),
               "certainly_truncated_by_reranker_pair(LB+query>512)": float(((lb + QUERY_PREFIX) > 512).mean())}
        if not isinstance(tk, str):
            for name, t in tk.items():
                n = np.array([len(t.encode(c).ids) for c in cs])
                lim = 256 if name == "embedder" else 512 - QUERY_PREFIX
                row[f"EXACT_{name}_tokens_p50"] = float(np.percentile(n, 50)); row[f"EXACT_{name}_tokens_p95"] = float(np.percentile(n, 95))
                row[f"EXACT_{name}_truncation_rate"] = float((n > lim).mean())
        out["by_chunk_words"][w] = row
    write_json("c_tokenize.json", out)
    print(f"corpus={d} files={nfiles} words={out['total_words']} stand-in={out['corpus_is_standin']} exact={out['exact_mode']}")
    for w, r in out["by_chunk_words"].items(): print(w, {k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items()})

if __name__ == "__main__":
    main()
