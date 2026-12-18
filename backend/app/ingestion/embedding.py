"""Pinned bge-small-en-v1.5 ONNX embedding wrapper and real tokenizer adapter.

The wrapper is lazy and thread-safe, loads only the pinned Task 02 ONNX mirror
snapshot into ``MODEL_CACHE_DIR``, batches inputs with bounded batch size and
ONNX thread settings, validates 384-dimension finite non-zero vectors, and never
logs or echoes document/model input text in errors.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any, Protocol

from fastembed import TextEmbedding
from huggingface_hub import snapshot_download
from tokenizers import Tokenizer

from app.core.config import Settings
from app.ingestion.chunking import TokenizerProtocol
from app.ingestion.model_config import (
    BGE_ALLOW_PATTERNS,
    BGE_MODEL_ID,
    BGE_MODEL_REVISION,
    BGE_ONNX_REPO,
)

EMBEDDING_DIMENSION = 384
DEFAULT_BATCH_SIZE = 32
MAX_BATCH_SIZE = 256
# bge-small-en-v1.5 adds a CLS/SEP pair around content tokens.
SPECIAL_TOKEN_BUDGET = 2


class EmbeddingError(Exception):
    """Base class for safe, typed embedding/tokenizer errors."""


class EmbeddingLoadError(EmbeddingError):
    """Pinned model snapshot/tokenizer loading failed."""


class EmbeddingConfigurationError(EmbeddingError, ValueError):
    """Invalid wrapper/model/batch configuration."""


class EmbeddingInputError(EmbeddingError, ValueError):
    """Invalid embedding input (empty/blank/malformed)."""


class EmbeddingOutputError(EmbeddingError, ValueError):
    """Model output shape/count/value validation failed."""


class RawTokenizerProtocol(Protocol):
    """Subset of tokenizers.Tokenizer used by the bge tokenizer adapter."""

    def encode(self, text: str, *, add_special_tokens: bool = True) -> Any: ...

    def decode(self, ids: Sequence[int], *, skip_special_tokens: bool = True) -> str: ...


class BgeTokenizerAdapter(TokenizerProtocol):
    """Adapter exposing count_tokens/truncate_to_tokens over the pinned bge tokenizer.

    Token counts include tokenizer special tokens (matching FastEmbed's
    TextEmbedding.token_count). Truncation respects max_tokens including special
    tokens and returns decoded text that re-encodes within the ceiling.
    """

    def __init__(self, raw_tokenizer: RawTokenizerProtocol) -> None:
        self._tokenizer = raw_tokenizer
        self._lock = threading.RLock()
        no_truncation = getattr(raw_tokenizer, "no_truncation", None)
        if callable(no_truncation):
            no_truncation()

    def count_tokens(self, text: str) -> int:
        if not isinstance(text, str):
            raise EmbeddingInputError("tokenizer input must be text")
        try:
            with self._lock:
                encoding = self._tokenizer.encode(text, add_special_tokens=True)
                return len(list(encoding.ids))
        except EmbeddingError:
            raise
        except Exception as exc:
            raise EmbeddingError(f"tokenizer count failed ({type(exc).__name__})") from None

    def truncate_to_tokens(self, text: str, max_tokens: int) -> str:
        if max_tokens <= 0:
            raise ValueError("max_tokens must be greater than zero")
        if not isinstance(text, str):
            raise EmbeddingInputError("tokenizer input must be text")
        try:
            with self._lock:
                full_ids = list(self._tokenizer.encode(text, add_special_tokens=True).ids)
                if len(full_ids) <= max_tokens:
                    return text
                content_ids = list(self._tokenizer.encode(text, add_special_tokens=False).ids)
                max_content_tokens = max(0, max_tokens - SPECIAL_TOKEN_BUDGET)
                candidate_ids = content_ids[:max_content_tokens]
                while candidate_ids:
                    candidate = self._tokenizer.decode(candidate_ids, skip_special_tokens=True)
                    candidate_count = len(
                        list(self._tokenizer.encode(candidate, add_special_tokens=True).ids)
                    )
                    if candidate_count <= max_tokens:
                        return candidate
                    candidate_ids = candidate_ids[:-1]
                empty_count = len(list(self._tokenizer.encode("", add_special_tokens=True).ids))
                if empty_count <= max_tokens:
                    return ""
                raise EmbeddingError("tokenizer window too small for special tokens")
        except EmbeddingError:
            raise
        except Exception as exc:
            raise EmbeddingError(f"tokenizer truncate failed ({type(exc).__name__})") from None


def _default_snapshot_download(**kwargs: Any) -> str:
    return str(snapshot_download(**kwargs))


def _default_raw_tokenizer_factory(snapshot_path: Path) -> RawTokenizerProtocol:
    return Tokenizer.from_file(str(snapshot_path / "tokenizer.json"))


class BgeEmbeddingWrapper:
    """Lazy thread-safe bge embedding wrapper with injectable fakes for unit tests."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        batch_size: int | None = None,
        embed_batch_fn: Callable[[Sequence[str]], Sequence[Sequence[float]]] | None = None,
        tokenizer: TokenizerProtocol | None = None,
        snapshot_downloader: Callable[..., str] | None = None,
        model_factory: Callable[..., Any] | None = None,
        tokenizer_factory: Callable[[Path], RawTokenizerProtocol] | None = None,
    ) -> None:
        if (embed_batch_fn is None) != (tokenizer is None):
            raise EmbeddingConfigurationError(
                "injected embed_batch_fn and tokenizer must be provided together"
            )
        if settings is None and embed_batch_fn is None:
            raise EmbeddingConfigurationError(
                "settings or injected embed_batch_fn/tokenizer are required"
            )
        if batch_size is None:
            batch_size = DEFAULT_BATCH_SIZE
        if (
            isinstance(batch_size, bool)
            or not isinstance(batch_size, int)
            or batch_size <= 0
            or batch_size > MAX_BATCH_SIZE
        ):
            raise EmbeddingConfigurationError(f"batch_size must be between 1 and {MAX_BATCH_SIZE}")
        if settings is not None:
            if (
                settings.bge_model_id != BGE_MODEL_ID
                or settings.bge_model_revision != BGE_MODEL_REVISION
            ):
                raise EmbeddingLoadError(
                    "configured BGE model id/revision does not match pinned model"
                )

        self._settings = settings
        self._batch_size = batch_size
        self._injected_embed_batch_fn = embed_batch_fn
        self._injected_tokenizer = tokenizer
        self._snapshot_downloader = snapshot_downloader
        self._model_factory = model_factory
        self._tokenizer_factory = tokenizer_factory
        self._load_lock = threading.RLock()
        self._embed_lock = threading.RLock()
        self._model: Any | None = None
        self._tokenizer_adapter: BgeTokenizerAdapter | None = None

    @property
    def batch_size(self) -> int:
        return self._batch_size

    @property
    def tokenizer(self) -> TokenizerProtocol:
        if self._injected_tokenizer is not None:
            return self._injected_tokenizer
        _, adapter = self._ensure_real_backend()
        return adapter

    def _ensure_real_backend(self) -> tuple[Any, BgeTokenizerAdapter]:
        if self._model is not None and self._tokenizer_adapter is not None:
            return self._model, self._tokenizer_adapter
        with self._load_lock:
            if self._model is not None and self._tokenizer_adapter is not None:
                return self._model, self._tokenizer_adapter
            if self._settings is None:
                raise EmbeddingConfigurationError("real model settings are required")
            downloader = self._snapshot_downloader or _default_snapshot_download
            model_factory = self._model_factory or TextEmbedding
            tokenizer_factory = self._tokenizer_factory or _default_raw_tokenizer_factory
            cache_dir = self._settings.model_cache_dir
            try:
                snapshot_path = downloader(
                    repo_id=BGE_ONNX_REPO,
                    revision=self._settings.bge_model_revision,
                    cache_dir=str(cache_dir),
                    allow_patterns=list(BGE_ALLOW_PATTERNS),
                )
                model = model_factory(
                    model_name=self._settings.bge_model_id,
                    cache_dir=str(cache_dir),
                    threads=self._settings.worker_onnx_threads,
                    specific_model_path=str(snapshot_path),
                )
                raw_tokenizer = tokenizer_factory(Path(snapshot_path))
                adapter = BgeTokenizerAdapter(raw_tokenizer)
            except EmbeddingError:
                raise
            except Exception as exc:
                raise EmbeddingLoadError(
                    f"failed to load embedding model ({type(exc).__name__})"
                ) from None
            self._model = model
            self._tokenizer_adapter = adapter
            return model, adapter

    def _embed_batch(self, batch: Sequence[str]) -> Sequence[Sequence[float]]:
        if self._injected_embed_batch_fn is not None:
            try:
                return self._injected_embed_batch_fn(batch)
            except EmbeddingError:
                raise
            except Exception as exc:
                raise EmbeddingError(f"embedding inference failed ({type(exc).__name__})") from None
        model, _ = self._ensure_real_backend()
        try:
            return list(model.embed(list(batch), batch_size=len(batch)))  # type: ignore[no-any-return]
        except EmbeddingError:
            raise
        except Exception as exc:
            raise EmbeddingError(f"embedding inference failed ({type(exc).__name__})") from None

    @staticmethod
    def _validate_vectors(
        raw_vectors: Iterable[Any],
        expected_count: int,
    ) -> list[list[float]]:
        if raw_vectors is None or isinstance(raw_vectors, (str, bytes)):
            raise EmbeddingOutputError("embedding output malformed")
        try:
            vectors = list(raw_vectors)
        except Exception as exc:
            raise EmbeddingOutputError(
                f"embedding output malformed ({type(exc).__name__})"
            ) from None
        if len(vectors) != expected_count:
            raise EmbeddingOutputError("embedding output count mismatch")
        validated: list[list[float]] = []
        for vector in vectors:
            if vector is None or isinstance(vector, (str, bytes)):
                raise EmbeddingOutputError("embedding output malformed")
            try:
                values = [float(value) for value in vector]
            except Exception as exc:
                raise EmbeddingOutputError(
                    f"embedding output malformed ({type(exc).__name__})"
                ) from None
            if len(values) != EMBEDDING_DIMENSION:
                raise EmbeddingOutputError("embedding dimension mismatch")
            if any(not math.isfinite(value) for value in values):
                raise EmbeddingOutputError("embedding contains non-finite value")
            if sum(value * value for value in values) <= 0.0:
                raise EmbeddingOutputError("embedding vector is zero")
            validated.append(values)
        return validated

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        if isinstance(texts, (str, bytes)):
            raise EmbeddingInputError("embedding input must be a sequence of texts")
        try:
            text_list = list(texts)
        except Exception as exc:
            raise EmbeddingInputError(f"embedding input malformed ({type(exc).__name__})") from None
        if not text_list:
            raise EmbeddingInputError("embedding input must not be empty")
        for text in text_list:
            if not isinstance(text, str) or not text.strip():
                raise EmbeddingInputError("embedding input must contain non-empty text")

        results: list[list[float]] = []
        with self._embed_lock:
            for start in range(0, len(text_list), self._batch_size):
                batch = text_list[start : start + self._batch_size]
                raw_batch = self._embed_batch(batch)
                results.extend(self._validate_vectors(raw_batch, len(batch)))
        return results

    def embed_text(self, text: str) -> list[float]:
        if not isinstance(text, str) or not text.strip():
            raise EmbeddingInputError("embedding input must contain non-empty text")
        return self.embed_texts([text])[0]
