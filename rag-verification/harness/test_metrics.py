import math, numpy as np
from metrics import *
def test_recall_mrr_ndcg_hand_computed():
    ranked = ["a", "b", "c", "d"]; rel = {"b", "d"}
    assert recall_at_k(ranked, rel, 2) == 0.5
    assert mrr_at_k(ranked, rel, 4) == 0.5
    dcg = 1 / math.log2(3) + 1 / math.log2(5); idcg = 1 / math.log2(2) + 1 / math.log2(3)
    assert abs(ndcg_at_k(ranked, rel, 4) - dcg / idcg) < 1e-12
def test_perfect_ranking():
    assert ndcg_at_k(["x", "y"], {"x", "y"}, 2) == 1.0
def test_rrf_known_values():
    # d1: ranks 1 and 2 -> 1/61+1/62 ; d2: ranks 2 and 1 -> same ; d3 rank 3 in one list -> 1/63
    r = rrf(["d1", "d2", "d3"], ["d2", "d1"])
    assert r[:2] == ["d1", "d2"] and r[2] == "d3"
def test_threshold_derivation_and_holdout():
    rng = np.random.default_rng(0)
    s_a = rng.normal(0.8, 0.1, 500); s_u = rng.normal(0.3, 0.1, 500)
    dev = derive_threshold(np.r_[s_a[:250], s_u[:250]], np.r_[np.ones(250, bool), np.zeros(250, bool)], max_false_answer=0.05)
    held = apply_threshold(dev["threshold"], np.r_[s_a[250:], s_u[250:]], np.r_[np.ones(250, bool), np.zeros(250, bool)])
    assert dev["false_answer_rate"] <= 0.05 and held["false_answer_rate"] < 0.10 and held["false_refusal_rate"] < 0.05
def test_split_is_deterministic_and_disjoint():
    q = [f"q{i}" for i in range(100)]; d1, h1 = split_dev_heldout(q); d2, h2 = split_dev_heldout(q)
    assert d1 == d2 and not set(d1) & set(h1) and len(d1) + len(h1) == 100
