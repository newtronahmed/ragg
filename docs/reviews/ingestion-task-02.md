# Review: Ingestion Task 02 — pinned model runtime and cache spike

- Date: 2026-12-17
- Branch: `ingestion/task-02-model-spike`
- Spec: `specs/02-ingestion-tasks.md` Task 02, `specs/02-ingestion-plan.md`,
  `specs/02-ingestion-slice.md`
- Reviewer: `reviewer` read-only subagent, model `commandcode/z-ai/glm-5.3-flash#high`
- Verdict: pass after fixes; no blocking findings

## Acceptance checks

- Pinned CPU ONNX runtime verified: `fast-gliner 0.4.1` over ONNX Runtime,
  `fastembed 0.10.0`, `onnxruntime 1.32.0`, `tokenizers 0.23.3`, no torch/GPU
  in lock; `uv sync --frozen` green.
- Models pinned with exact revisions/artifact hashes/sizes: bge-small-en-v1.5
  (384 dims, 512-token truncation verified) via FastEmbed ONNX mirror repo
  `Qdrant/bge-small-en-v1.5-onnx-Q`; GLiNER `gliner_small-v2.1` int8 with fixed
  schema mapping `organization/date/money/reference id` ->
  `organizations/dates/monetary_values/reference_ids`.
- Online/cached and offline spike runs both exit 0; offline run uses
  `local_files_only=True` on every snapshot/model call; cache missing/invalid
  checks fail loudly with asserted error types.
- Evidence records package versions, model IDs/revisions, sizes/SHA-256,
  cache path, timings, and synthetic sample entities only; no production
  content or secret values.
- Fixed schema label mapping deterministic; multilingual int8 probe miss
  recorded with rationale for choosing the verified small-v2.1 int8 model.

## Findings and resolutions

| Severity | Location | Finding | Action |
| --- | --- | --- | --- |
| Important | `model_config.py`, `config.py`, `.env.example`, evidence | `BGE_MODEL_REVISION` belongs to FastEmbed ONNX mirror repo, not BAAI repo; pin enforcement ambiguous for Task 07 | Renamed constant to explicit `BGE_ONNX_REPO`; documented in config comment, `.env.example`, and evidence that Task 07 must resolve `snapshot_download(BGE_ONNX_REPO, revision)` + `specific_model_path` and not rely on FastEmbed latest resolution |
| Minor | `scripts/spike-ingestion-models.py` | `HF_HUB_OFFLINE` set after `huggingface_hub` import | Set before imports when `--offline` in argv; evidence notes `local_files_only` is effective guarantee |
| Minor | evidence | Referenced non-existent review record | Created `docs/reviews/ingestion-task-02.md` |
| Minor | evidence | Candidate `--with` package provenance not recorded | Added note that candidate probe used `uv run --with fast-gliner` pre-pin at same version 0.4.1 |
| Minor | evidence | `resolve_seconds` omitted from summary | Added warm offline `resolve_seconds` and updated run timings |
| Minor | evidence | huggingface-hub downgrade rationale missing | Added constraint note (`fast-gliner` requires `<1.0,>=0.16.4`, compatible with fastembed `<3.0`) |
| Minor | spike script | Cache failure checks caught any exception without asserting reason | Asserted expected exception types: `ValueError`, `LocalEntryNotFoundError`, `InvalidProtobuf`, `RuntimeError`; reran offline spike exit 0 |
| Minor | `config.py` cache-dir validator | Thought out of Task 02 scope | Confirmed `resolve_model_cache_dir` landed in Task 01 PR #8; Task 02 only changes model ID/revision defaults and adds explanatory comment |
| Minor | spike docstring | Clean-checkout `.env` requirement undocumented | Documented Settings environment requirement in script docstring |

## Verification evidence

- `uv --directory backend sync --frozen` -> exit 0.
- `uv --directory backend run python ../scripts/spike-ingestion-models.py` ->
  exit 0; cached/online summary verified.
- `uv --directory backend run python ../scripts/spike-ingestion-models.py
  --offline` -> exit 0; `HF_HUB_OFFLINE=1` + `local_files_only=True`; summary
  recorded in `evidence/ingestion-model-spike.md`.
- Cache miss/invalid self-checks all true with expected error types.
- `./scripts/check.sh`: ruff format/check clean, mypy 23 files OK, **76 unit
  tests passed**.
- `py_compile` script OK; `--help` output verified.

## PR #9 review notes (2026-12-17)

- Added explicit `local_files_only=offline` to the bge `TextEmbedding` load path
  in `_bge_check` so programmatic offline runs keep the per-call guarantee even
  after `huggingface_hub` import.
- Added code comment noting the corrupt-bge `InvalidProtobuf` assertion is
  coupled to the current onnxruntime internal exception name for future upgrade
  review.
- Re-ran spike online and `--offline`: both exit 0; `./scripts/check.sh` passes
  (76 unit tests).

## Follow-ups

- Task 07 wrapper must use `BGE_ONNX_REPO` + pinned revision +
  `specific_model_path` and GLiNER `GLINER_MODEL_ID` + pinned revision +
  `GLINER_ONNX_FILE` allow-pattern cache resolution.
