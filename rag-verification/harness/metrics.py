"""Retrieval metrics, RRF, and refusal-threshold derivation. Pure python/numpy; unit-tested in test_metrics.py."""
import math, hashlib
import numpy as np

def recall_at_k(ranked, rel, k):
    return len(set(ranked[:k]) & set(rel)) / len(rel) if rel else float("nan")

def mrr_at_k(ranked, rel, k):
    for i, d in enumerate(ranked[:k], 1):
        if d in rel: return 1.0 / i
    return 0.0

def ndcg_at_k(ranked, rel, k):
    rel = set(rel)
    dcg = sum(1.0 / math.log2(i + 1) for i, d in enumerate(ranked[:k], 1) if d in rel)
    idcg = sum(1.0 / math.log2(i + 1) for i in range(1, min(len(rel), k) + 1))
    return dcg / idcg if idcg else float("nan")

def rrf(*rankings, k=60):
    s = {}
    for r in rankings:
        for i, d in enumerate(r, 1): s[d] = s.get(d, 0.0) + 1.0 / (k + i)
    return [d for d, _ in sorted(s.items(), key=lambda x: (-x[1], x[0]))]

def evaluate(runs, qrels, ks=(5, 10, 25)):
    """runs: {qid: [doc ids ranked]}; qrels: {qid: set(relevant)}; only answerable queries (non-empty qrels) are scored."""
    out = {}
    for k in ks:
        rows = [(recall_at_k(runs[q], r, k), ndcg_at_k(runs[q], r, k), mrr_at_k(runs[q], r, k)) for q, r in qrels.items() if r and q in runs]
        a = np.array(rows); out[k] = {"recall": float(a[:, 0].mean()), "ndcg": float(a[:, 1].mean()), "mrr": float(a[:, 2].mean()), "n": len(rows)}
    return out

def split_dev_heldout(qids, frac_dev=0.5, salt="v1"):
    dev, held = [], []
    for q in qids: (dev if int(hashlib.sha256(f"{salt}{q}".encode()).hexdigest(), 16) % 1000 < frac_dev * 1000 else held).append(q)
    return dev, held

def derive_threshold(scores, answerable, grid=None, max_false_answer=0.05):
    """scores: top reranker score per query; answerable: bool per query. Pick the LOWEST threshold (fewest refusals)
    whose false-answer rate on unanswerable queries <= max_false_answer. Returns threshold + stats."""
    s, a = np.asarray(scores, float), np.asarray(answerable, bool)
    grid = np.unique(s) if grid is None else grid
    best = None
    for t in sorted(grid):
        fa = float(((s >= t) & ~a).sum() / max((~a).sum(), 1))      # unanswerable but answered
        fr = float(((s < t) & a).sum() / max(a.sum(), 1))           # answerable but refused
        if fa <= max_false_answer: best = {"threshold": float(t), "false_answer_rate": fa, "false_refusal_rate": fr}; break
    return best

def apply_threshold(t, scores, answerable):
    s, a = np.asarray(scores, float), np.asarray(answerable, bool)
    return {"threshold": t, "false_answer_rate": float(((s >= t) & ~a).sum() / max((~a).sum(), 1)),
            "false_refusal_rate": float(((s < t) & a).sum() / max(a.sum(), 1)), "refusal_rate": float((s < t).mean()), "n": int(len(s))}
