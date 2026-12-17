# Ingestion Task 02 evidence — pinned model runtime and cache spike

- Date (UTC): 2026-12-17
- Branch: `ingestion/task-02-model-spike`
- Spec: `specs/02-ingestion-tasks.md` Task 02
- Spike script: `scripts/spike-ingestion-models.py`

## Pinned runtime and artifacts

- Runtime packages (verified installed in backend env; `uv.lock` updated):
  - `fast-gliner==0.4.1` (Rust inference engine over ONNX Runtime; no PyTorch;
    candidate-phase probe used `uv --directory backend run --with fast-gliner`
    before pinning the same version 0.4.1 into `pyproject.toml`/`uv.lock`)
  - `fastembed==0.10.0` (bge tokenizer + ONNX embedding)
  - `onnxruntime==1.32.0`, `tokenizers==0.23.3`, `huggingface-hub==0.36.2`,
    `pydantic==2.14.4`, `numpy==2.5.5`
  - `huggingface-hub` resolved to 0.36.2 because `fast-gliner 0.4.1` requires
    `huggingface-hub<1.0,>=0.16.4`; `fastembed 0.10.0` allows `<3.0`, so the
    downgrade is compatible and verified by the spike + unit suite.
- Cache path: `<repo>/backend/.cache/models` (`MODEL_CACHE_DIR` default;
  ignored by git).

### bge-small-en-v1.5

- `BGE_MODEL_ID=BAAI/bge-small-en-v1.5`
- FastEmbed ONNX mirror repo `Qdrant/bge-small-en-v1.5-onnx-Q` (`BGE_ONNX_REPO`)
- Pinned revision `aa8f8b060edb00e03bfdd08813a2949946c8ba55` (commit of the
  ONNX mirror repo, not the BAAI repo)
- Pin enforcement: `BGE_MODEL_REVISION` applies to `BGE_ONNX_REPO`; the spike
  resolves `snapshot_download(BGE_ONNX_REPO, revision=...)` and passes
  `specific_model_path` to FastEmbed. Task 07 wrappers must replicate this
  rather than relying on FastEmbed's default latest-revision resolution.
- `model_optimized.onnx`: 66,465,124 bytes, SHA-256
  `51f1bd0addd6e859e42c2c8021a5e5461385bb676a649f4b269aa445449f2431`
- `tokenizer.json`: 711,396 bytes, SHA-256
  `d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66`

### GLiNER fixed schema

- `GLINER_MODEL_ID=onnx-community/gliner_small-v2.1`
- Pinned revision `8142fb00740ccea973e64b1272949ff48653df5e`
- ONNX file `onnx/model_int8.onnx`: 183,403,734 bytes, SHA-256
  `c76c90920547fd937aaf505e7f2de5ec73168bf1c25abbb55a298104cb061400`
- `tokenizer.json`: 8,657,198 bytes, SHA-256
  `677203884d026e721115cf0daccf70ec4239545a13d6619e3e66d7151e0c9ce3`
- Model labels mapped deterministically to the fixed schema:
  `organization -> organizations`, `date -> dates`,
  `money -> monetary_values`, `reference id -> reference_ids`.
- Probe note: the multilingual `onnx-community/gliner_multi-v2.1` int8
  variant was downloaded/probed first but produced missed entities on the
  fixed-schema synthetic sample with the same runtime; the verified
  `gliner_small-v2.1` int8 model was selected and pinned instead (English
  model, CPU-only).

## Observed behavior (synthetic sample only)

Command (online/cached run): `uv --directory backend run python
../scripts/spike-ingestion-models.py` -> exit 0.

Command (offline run, `--offline` sets `HF_HUB_OFFLINE=1` before imports and
passes `local_files_only=True` on every model/snapshot call; the explicit
`local_files_only` arguments are the effective guarantee):
`uv --directory backend run python ../scripts/spike-ingestion-models.py
--offline` -> exit 0.

Sanitized summary from the offline run:

```json
{
  "mode": "offline",
  "cache_dir": "<repo>/backend/.cache/models",
  "embedding_max_tokens": 512,
  "worker_onnx_threads": 1,
  "bge": {
    "model_id": "BAAI/bge-small-en-v1.5",
    "onnx_repo": "Qdrant/bge-small-en-v1.5-onnx-Q",
    "revision": "aa8f8b060edb00e03bfdd08813a2949946c8ba55",
    "resolve_seconds": 0.0,
    "raw_token_count": 1822,
    "truncated_token_count": 512,
    "truncated_text_chars": 2675,
    "embedding_dimension": 384,
    "embedding_l2_norm": 1.0,
    "embed_seconds": 0.018
  },
  "gliner": {
    "model_id": "onnx-community/gliner_small-v2.1",
    "revision": "8142fb00740ccea973e64b1272949ff48653df5e",
    "onnx_file": "onnx/model_int8.onnx",
    "model_labels": ["organization", "date", "money", "reference id"],
    "load_seconds": 0.658,
    "predict_seconds": 0.016,
    "entity_count": 5,
    "entities": [
      {"type": "organizations", "raw_text": "Acme Corporation", "start": 0, "end": 16, "score": 0.901703},
      {"type": "organizations", "raw_text": "Beta Supplies Ltd", "start": 59, "end": 76, "score": 0.878236},
      {"type": "dates", "raw_text": "March 14, 2026", "start": 80, "end": 94, "score": 0.935213},
      {"type": "monetary_values", "raw_text": "$12,500.00 USD", "start": 99, "end": 113, "score": 0.612749},
      {"type": "reference_ids", "raw_text": "SKU-7788", "start": 126, "end": 134, "score": 0.657786}
    ]
  },
  "cache_miss": {
    "bge_missing_cache_failed_loudly": true,
    "bge_missing_cache_error": "ValueError",
    "gliner_missing_cache_failed_loudly": true,
    "gliner_missing_cache_error": "LocalEntryNotFoundError",
    "bge_invalid_cache_failed_loudly": true,
    "bge_invalid_cache_error": "InvalidProtobuf",
    "gliner_invalid_cache_failed_loudly": true,
    "gliner_invalid_cache_error": "RuntimeError"
  }
}
```

- bge tokenizer raw long-text count 1822 tokens; truncation to the 512-token
  window produced 512 tokens with non-empty decoded text; embedding was
  384-dimensional finite with L2 norm 1.0 (non-zero).
- GLiNER fixed-schema prediction detected all four canonical entity types on
  the synthetic sample with offsets matching `text[start:end]`; CPU predict
  0.016 s and load 0.658 s from warm offline cache.
- Empty cache with offline/local-only mode failed loudly for both models with
  asserted expected error types (`ValueError` for bge,
  `LocalEntryNotFoundError` for GLiNER); a syntactically corrupt ONNX snapshot
  failed loudly for both models (`InvalidProtobuf` for bge,
  `RuntimeError` for GLiNER).

## Config and package changes

- `backend/pyproject.toml` / `backend/uv.lock`: added `fast-gliner==0.4.1`
  resolution (huggingface-hub constrained to 0.36.2; no torch added).
- `backend/app/ingestion/model_config.py`: pinned model IDs/revisions, cache
  allow patterns, ONNX file, fixed GLiNER label mapping.
- `backend/app/core/config.py`, `.env.example`, `backend/tests/unit/test_config.py`:
  model ID/revision defaults updated to verified pinned values; unit tests
  updated.
- `scripts/spike-ingestion-models.py`: spike script with `--offline` mode and
  cache missing/invalid failure checks.
- `./scripts/check.sh`: ruff format/check clean, mypy 23 files OK, 76 unit
  tests passed.
- Review record: `docs/reviews/ingestion-task-02.md` (PR #9 review note
  applied: explicit `local_files_only=offline` on bge load; both online and
  offline spike reruns exit 0; check.sh 76 unit tests pass).
