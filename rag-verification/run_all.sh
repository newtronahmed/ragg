#!/usr/bin/env bash
# Order matters: b builds the 'recall' DB that a2/b2/d use.
set -u; cd "$(dirname "$0")/harness"
python -m pytest -q test_citations.py test_metrics.py          # code self-tests (verify the harness, not the spec)
python a_spec_ddl.py                                            # (a) spec DDL + RRF verbatim, static source checks
python b_hnsw_recall.py                                         # (b) HNSW recall vs exact kNN
python a2_vector_plan.py                                        # (a) EXPLAIN ANALYZE BUFFERS, spec vs restructured
python b2_prepared_flip.py                                      # prepared-statement behaviour
python a3_asyncpg_cast.py || echo "a3 needs a unix-socket DSN; edit URL"   # spec controller binding
python c_tokenize.py                                            # (c) token budget (CORPUS_DIR=<your docs>; set HF access for EXACT mode)
python e_leak.py                                                # (e) tenant isolation
python d_bench.py                                               # (d) set RERANK_DIR, GROQ_API_KEY, install fastembed for all stages
# Step 3 needs labelled data in data/: python f_ablation.py ingest && python f_ablation.py run
