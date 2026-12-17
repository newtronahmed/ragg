#!/usr/bin/env python3
"""Fail-fast spike for pinned bge and GLiNER ONNX CPU models and cache behavior.

Usage (from repo root):
    uv --directory backend run python ../scripts/spike-ingestion-models.py
    uv --directory backend run python ../scripts/spike-ingestion-models.py --offline

The spike downloads pinned model revisions into MODEL_CACHE_DIR if needed,
verifies bge tokenizer truncation and 384-dimension embeddings, verifies GLiNER
fixed-schema entity extraction on CPU, and checks that an empty cache with
offline/local-only mode fails loudly for both models. It prints a JSON summary
and exits non-zero on any failure. It uses the application Settings loader, so
the normal Settings environment (root `.env` or exported variables) is required
even though only model/cache settings are exercised.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

if "--offline" in sys.argv:
    # Must be set before huggingface_hub is imported: it reads the offline flag
    # into module constants at import time. Explicit local_files_only=True
    # arguments remain the effective per-call guarantee.
    os.environ["HF_HUB_OFFLINE"] = "1"

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fast_gliner import FastGLiNER  # noqa: E402
from fastembed import TextEmbedding  # noqa: E402
from huggingface_hub import snapshot_download  # noqa: E402
from huggingface_hub.errors import LocalEntryNotFoundError  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.ingestion.model_config import (  # noqa: E402
    BGE_ALLOW_PATTERNS,
    BGE_MODEL_ID,
    BGE_MODEL_REVISION,
    BGE_ONNX_REPO,
    GLINER_ALLOW_PATTERNS,
    GLINER_LABEL_TO_TYPE,
    GLINER_MODEL_ID,
    GLINER_MODEL_LABELS,
    GLINER_MODEL_REVISION,
    GLINER_ONNX_FILE,
)

BGE_SAMPLE_TEXT = "The procurement contract PRD-2048 was signed on March 14, 2026."
BGE_LONG_TEXT = "This synthetic sentence is repeated to exceed the embedding window. " * 140
GLINER_SAMPLE_TEXT = (
    "Acme Corporation signed Procurement Contract PRD-2048 with Beta Supplies Ltd "
    "on March 14, 2026 for $12,500.00 USD. Reference: SKU-7788."
)


def _load_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]


def _assert_pinned_config(settings: Settings) -> None:
    expected = (
        settings.bge_model_id,
        settings.bge_model_revision,
        settings.gliner_model_id,
        settings.gliner_model_revision,
    )
    pinned = (
        BGE_MODEL_ID,
        BGE_MODEL_REVISION,
        GLINER_MODEL_ID,
        GLINER_MODEL_REVISION,
    )
    if expected != pinned:
        raise AssertionError(
            "Settings model identifiers/revisions do not match pinned spike constants: "
            f"settings={expected!r} pinned={pinned!r}"
        )


def _bge_check(settings: Settings, offline: bool) -> dict[str, Any]:
    cache_dir = settings.model_cache_dir
    t0 = time.perf_counter()
    snapshot_path = snapshot_download(
        repo_id=BGE_ONNX_REPO,
        revision=settings.bge_model_revision,
        cache_dir=str(cache_dir),
        allow_patterns=list(BGE_ALLOW_PATTERNS),
        local_files_only=offline,
    )
    download_seconds = time.perf_counter() - t0
    text_embedding = TextEmbedding(
        model_name=settings.bge_model_id,
        cache_dir=str(cache_dir),
        threads=settings.worker_onnx_threads,
        specific_model_path=snapshot_path,
        local_files_only=offline,
    )

    tokenizer = text_embedding.model.tokenizer
    tokenizer.no_truncation()
    raw_token_count = len(tokenizer.encode(BGE_LONG_TEXT).ids)
    tokenizer.enable_truncation(max_length=settings.embedding_max_tokens)
    truncated_encoding = tokenizer.encode(BGE_LONG_TEXT)
    truncated_token_count = len(truncated_encoding.ids)
    truncated_text = tokenizer.decode(truncated_encoding.ids, skip_special_tokens=True)
    if raw_token_count <= settings.embedding_max_tokens:
        raise AssertionError(
            f"bge tokenizer long-text count {raw_token_count} did not exceed window "
            f"{settings.embedding_max_tokens}"
        )
    if truncated_token_count > settings.embedding_max_tokens:
        raise AssertionError(
            f"bge truncation produced {truncated_token_count} tokens "
            f"(limit {settings.embedding_max_tokens})"
        )
    if not truncated_text:
        raise AssertionError("bge truncation decoded to empty text")
    if text_embedding.token_count(BGE_LONG_TEXT) > settings.embedding_max_tokens:
        raise AssertionError("TextEmbedding.token_count exceeded embedding window")

    embed_started = time.perf_counter()
    embeddings = list(
        text_embedding.embed(
            [BGE_SAMPLE_TEXT],
            batch_size=8,
            parallel=None,
        )
    )
    embed_seconds = time.perf_counter() - embed_started
    if len(embeddings) != 1:
        raise AssertionError(f"expected 1 bge embedding, got {len(embeddings)}")
    vector = [float(value) for value in embeddings[0]]
    if len(vector) != 384:
        raise AssertionError(f"expected 384-dim embedding, got {len(vector)}")
    if not all(math.isfinite(value) for value in vector):
        raise AssertionError("bge embedding contains non-finite values")
    norm = math.sqrt(sum(value * value for value in vector))
    if norm <= 0.0:
        raise AssertionError("bge embedding is all zeroes")

    return {
        "model_id": settings.bge_model_id,
        "onnx_repo": BGE_ONNX_REPO,
        "revision": settings.bge_model_revision,
        "snapshot_path": snapshot_path,
        "resolve_seconds": round(download_seconds, 3),
        "raw_token_count": raw_token_count,
        "truncated_token_count": truncated_token_count,
        "truncated_text_chars": len(truncated_text),
        "embedding_dimension": len(vector),
        "embedding_l2_norm": round(norm, 6),
        "embed_seconds": round(embed_seconds, 3),
    }


def _gliner_check(settings: Settings, offline: bool) -> dict[str, Any]:
    load_started = time.perf_counter()
    model = FastGLiNER.from_pretrained(
        model_id=settings.gliner_model_id,
        onnx_path=GLINER_ONNX_FILE,
        execution_provider="cpu",
        revision=settings.gliner_model_revision,
        cache_dir=str(settings.model_cache_dir),
        allow_patterns=list(GLINER_ALLOW_PATTERNS),
        local_files_only=offline,
    )
    load_seconds = time.perf_counter() - load_started

    predict_started = time.perf_counter()
    entities = model.predict_entities(GLINER_SAMPLE_TEXT, list(GLINER_MODEL_LABELS))
    predict_seconds = time.perf_counter() - predict_started
    if not isinstance(entities, list):
        raise AssertionError("GLiNER single-text prediction did not return a list")

    observed_labels = {str(entity.get("label")) for entity in entities}
    missing_labels = set(GLINER_MODEL_LABELS) - observed_labels
    if missing_labels:
        raise AssertionError(f"GLiNER missed fixed schema labels: {sorted(missing_labels)}")

    normalized_entities: list[dict[str, Any]] = []
    for entity in entities:
        label = str(entity["label"])
        start = int(entity["start"])
        end = int(entity["end"])
        raw_text = str(entity["text"])
        if label not in GLINER_LABEL_TO_TYPE:
            raise AssertionError(f"unexpected GLiNER label: {label!r}")
        if not (0 <= start <= end <= len(GLINER_SAMPLE_TEXT)):
            raise AssertionError(f"invalid entity offsets: {start}..{end}")
        if GLINER_SAMPLE_TEXT[start:end] != raw_text:
            raise AssertionError("GLiNER entity text does not match its offsets")
        normalized_entities.append(
            {
                "type": GLINER_LABEL_TO_TYPE[label],
                "raw_text": raw_text,
                "start": start,
                "end": end,
                "score": round(float(entity["score"]), 6),
            }
        )

    return {
        "model_id": settings.gliner_model_id,
        "revision": settings.gliner_model_revision,
        "onnx_file": GLINER_ONNX_FILE,
        "model_labels": list(GLINER_MODEL_LABELS),
        "load_seconds": round(load_seconds, 3),
        "predict_seconds": round(predict_seconds, 3),
        "entity_count": len(normalized_entities),
        "entities": normalized_entities,
    }


def _cache_miss_checks(settings: Settings, bge_snapshot_path: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="ragg-model-miss-") as tmp_cache:
        bge_failed = False
        try:
            TextEmbedding(
                model_name=settings.bge_model_id,
                cache_dir=tmp_cache,
                threads=1,
                local_files_only=True,
            )
        except ValueError as exc:
            bge_failed = True
            result["bge_missing_cache_error"] = type(exc).__name__
        except Exception as exc:  # noqa: BLE001 - unexpected failure reason
            raise AssertionError(
                f"bge empty-cache check failed unexpectedly: {type(exc).__name__}"
            ) from exc
        if not bge_failed:
            raise AssertionError("bge unexpectedly loaded from an empty offline cache")

        gliner_failed = False
        try:
            FastGLiNER.from_pretrained(
                model_id=settings.gliner_model_id,
                onnx_path=GLINER_ONNX_FILE,
                execution_provider="cpu",
                revision=settings.gliner_model_revision,
                cache_dir=tmp_cache,
                allow_patterns=list(GLINER_ALLOW_PATTERNS),
                local_files_only=True,
            )
        except LocalEntryNotFoundError as exc:
            gliner_failed = True
            result["gliner_missing_cache_error"] = type(exc).__name__
        except Exception as exc:  # noqa: BLE001 - unexpected failure reason
            raise AssertionError(
                f"GLiNER empty-cache check failed unexpectedly: {type(exc).__name__}"
            ) from exc
        if not gliner_failed:
            raise AssertionError("GLiNER unexpectedly loaded from an empty offline cache")

    result["bge_missing_cache_failed_loudly"] = True
    result["gliner_missing_cache_failed_loudly"] = True

    gliner_snapshot_path = snapshot_download(
        repo_id=settings.gliner_model_id,
        revision=settings.gliner_model_revision,
        cache_dir=str(settings.model_cache_dir),
        allow_patterns=list(GLINER_ALLOW_PATTERNS),
        local_files_only=True,
    )
    with tempfile.TemporaryDirectory(prefix="ragg-model-invalid-") as tmp_invalid:
        bge_corrupt = Path(tmp_invalid) / "bge"
        bge_corrupt.mkdir()
        for name in BGE_ALLOW_PATTERNS:
            if name.endswith(".json"):
                shutil.copy2(Path(bge_snapshot_path) / name, bge_corrupt / name)
        (bge_corrupt / "model_optimized.onnx").write_bytes(b"not an onnx model")
        bge_invalid_failed = False
        try:
            TextEmbedding(
                model_name=settings.bge_model_id,
                cache_dir=tmp_invalid,
                threads=1,
                specific_model_path=str(bge_corrupt),
                local_files_only=True,
            )
        except Exception as exc:  # noqa: BLE001 - expected loud failure
            # Coupled to current onnxruntime internal exception name; update
            # deliberately if onnxruntime is upgraded and the type changes.
            if type(exc).__name__ != "InvalidProtobuf":
                raise AssertionError(
                    f"bge invalid-cache check raised unexpected type: {type(exc).__name__}"
                ) from exc
            bge_invalid_failed = True
            result["bge_invalid_cache_error"] = type(exc).__name__
        if not bge_invalid_failed:
            raise AssertionError("bge unexpectedly loaded from a corrupted cache")

        gliner_corrupt = Path(tmp_invalid) / "gliner"
        (gliner_corrupt / "onnx").mkdir(parents=True)
        for item in Path(gliner_snapshot_path).iterdir():
            if item.is_file():
                shutil.copy2(item, gliner_corrupt / item.name)
        (gliner_corrupt / GLINER_ONNX_FILE).write_bytes(b"not an onnx model")
        gliner_invalid_failed = False
        try:
            FastGLiNER.from_pretrained(
                model_id=str(gliner_corrupt),
                onnx_path=GLINER_ONNX_FILE,
                execution_provider="cpu",
            )
        except RuntimeError as exc:
            gliner_invalid_failed = True
            result["gliner_invalid_cache_error"] = type(exc).__name__
        except Exception as exc:  # noqa: BLE001 - unexpected failure reason
            raise AssertionError(
                f"GLiNER invalid-cache check raised unexpected type: {type(exc).__name__}"
            ) from exc
        if not gliner_invalid_failed:
            raise AssertionError("GLiNER unexpectedly loaded from a corrupted cache")

    result["bge_invalid_cache_failed_loudly"] = True
    result["gliner_invalid_cache_failed_loudly"] = True
    return result


def run(offline: bool) -> dict[str, Any]:
    if offline and os.environ.get("HF_HUB_OFFLINE") not in {"1", "TRUE", "true"}:
        # Programmatic invocation after imports: explicit local_files_only=True
        # below remains the effective offline guarantee.
        os.environ["HF_HUB_OFFLINE"] = "1"
    settings = _load_settings()
    _assert_pinned_config(settings)
    settings.model_cache_dir.mkdir(parents=True, exist_ok=True)
    bge_result = _bge_check(settings, offline)
    summary = {
        "mode": "offline" if offline else "online_or_cached",
        "cache_dir": str(settings.model_cache_dir),
        "worker_onnx_threads": settings.worker_onnx_threads,
        "embedding_max_tokens": settings.embedding_max_tokens,
        "bge": bge_result,
        "gliner": _gliner_check(settings, offline),
        "cache_miss": _cache_miss_checks(settings, bge_result["snapshot_path"]),
    }
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--offline",
        action="store_true",
        help="require cached model artifacts and make no network requests",
    )
    args = parser.parse_args(argv)
    try:
        summary = run(offline=args.offline)
    except Exception as exc:  # noqa: BLE001 - fail loudly with safe detail
        print(f"spike-ingestion-models: FAILED ({type(exc).__name__}: {exc})", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2, sort_keys=True))
    print("spike-ingestion-models: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
