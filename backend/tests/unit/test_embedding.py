"""Unit tests for the pinned bge embedding wrapper and tokenizer adapter.

No real model download/load happens here; deterministic fake tokenizers and
embedding backends are injected. Real model verification belongs to integration
tasks (21A/23A).
"""

from __future__ import annotations

import math
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.config import Settings
from app.ingestion.embedding import (
    EMBEDDING_DIMENSION,
    MAX_BATCH_SIZE,
    BgeEmbeddingWrapper,
    BgeTokenizerAdapter,
    EmbeddingConfigurationError,
    EmbeddingError,
    EmbeddingInputError,
    EmbeddingLoadError,
    EmbeddingOutputError,
)
from app.ingestion.model_config import (
    BGE_ALLOW_PATTERNS,
    BGE_MODEL_ID,
    BGE_MODEL_REVISION,
    BGE_ONNX_REPO,
)


class FakeRawTokenizer:
    """Deterministic whitespace-word tokenizer mimicking tokenizers.Tokenizer specials."""

    CLS_ID = 1
    SEP_ID = 2

    def __init__(self) -> None:
        self.no_truncation_called = False
        self.vocab: dict[str, int] = {}
        self.id_to_word: dict[int, str] = {}

    def no_truncation(self) -> None:
        self.no_truncation_called = True

    def _token_id(self, word: str) -> int:
        if word not in self.vocab:
            new_id = len(self.vocab) + 10
            self.vocab[word] = new_id
            self.id_to_word[new_id] = word
        return self.vocab[word]

    def encode(self, text: str, *, add_special_tokens: bool = True) -> Any:
        words = text.split()
        ids: list[int] = []
        if add_special_tokens:
            ids.append(self.CLS_ID)
        ids.extend(self._token_id(word) for word in words)
        if add_special_tokens:
            ids.append(self.SEP_ID)
        return SimpleNamespace(ids=ids)

    def decode(self, ids: Sequence[int], *, skip_special_tokens: bool = True) -> str:
        words: list[str] = []
        for token_id in ids:
            if skip_special_tokens and token_id in {self.CLS_ID, self.SEP_ID}:
                continue
            word = self.id_to_word.get(token_id)
            if word is not None:
                words.append(word)
        return " ".join(words)


def make_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **overrides: Any) -> Settings:
    env = {
        "ENV": "test",
        "EVAL_LOG_QUERIES": "false",
        "POSTGRES_DB": "hybrid_rag_test",
        "RAG_APP_DB_USER": "rag_app",
        "RAG_APP_DB_PASSWORD": "app-secret-password",
        "REDIS_PASSWORD": "redis-secret-password",
        "MINIO_ENDPOINT": "127.0.0.1:59000",
        "MINIO_ROOT_USER": "minio-user",
        "MINIO_ROOT_PASSWORD": "minio-secret-password",
        "MODEL_CACHE_DIR": str(tmp_path / "models"),
        "WORKER_ONNX_THREADS": "2",
    }
    env.update({key: str(value) for key, value in overrides.items()})
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return Settings(_env_file=None)  # type: ignore[call-arg]


def vector_for(text: str, *, dim: int = EMBEDDING_DIMENSION) -> list[float]:
    values = [0.0] * dim
    values[0] = float(len(text))
    values[1] = float(sum(ord(char) for char in text) % 97) or 1.0
    return values


class FakeModel:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], int | None]] = []

    def embed(self, texts: Sequence[str], *, batch_size: int | None = None) -> list[list[float]]:
        text_list = list(texts)
        self.calls.append((text_list, batch_size))
        return [vector_for(text) for text in text_list]


def fake_tokenizer() -> BgeTokenizerAdapter:
    return BgeTokenizerAdapter(FakeRawTokenizer())


def test_tokenizer_adapter_counts_specials_and_truncates_within_window() -> None:
    raw = FakeRawTokenizer()
    adapter = BgeTokenizerAdapter(raw)
    assert raw.no_truncation_called is True
    assert adapter.count_tokens("hello world") == 4  # CLS + 2 words + SEP
    assert adapter.count_tokens("") == 2

    short = "alpha beta gamma"
    assert adapter.count_tokens(short) == 5
    assert adapter.truncate_to_tokens(short, 10) == short

    long_text = " ".join(f"word{index}" for index in range(20))
    assert adapter.count_tokens(long_text) == 22
    truncated = adapter.truncate_to_tokens(long_text, 10)
    assert adapter.count_tokens(truncated) <= 10
    assert truncated.split() == [f"word{index}" for index in range(8)]
    assert "[CLS]" not in truncated and "[SEP]" not in truncated

    tighter = adapter.truncate_to_tokens(long_text, 5)
    assert adapter.count_tokens(tighter) <= 5
    assert tighter.split() == ["word0", "word1", "word2"]

    with pytest.raises(ValueError):
        adapter.truncate_to_tokens(long_text, 0)
    with pytest.raises(ValueError):
        adapter.truncate_to_tokens(long_text, -3)
    with pytest.raises(EmbeddingInputError):
        adapter.count_tokens(123)  # type: ignore[arg-type]
    with pytest.raises(EmbeddingInputError):
        adapter.truncate_to_tokens(123, 10)  # type: ignore[arg-type]


def test_tokenizer_truncation_backoff_loop_handles_decode_reencode_inflation() -> None:
    class InflatingTokenizer(FakeRawTokenizer):
        def decode(self, ids: Sequence[int], *, skip_special_tokens: bool = True) -> str:
            base = super().decode(ids, skip_special_tokens=skip_special_tokens)
            if not base:
                return ""
            return " ".join(f"{word} inflated" for word in base.split())

    raw = InflatingTokenizer()
    adapter = BgeTokenizerAdapter(raw)
    long_text = " ".join(f"word{index}" for index in range(20))
    truncated = adapter.truncate_to_tokens(long_text, 10)
    assert adapter.count_tokens(truncated) <= 10
    words = truncated.split()
    assert words
    assert len(words) % 2 == 0
    assert all(word == "inflated" for word in words[1::2])


def test_tokenizer_adapter_errors_are_safe_and_typed() -> None:
    secret = "SENSITIVE-MODEL-INPUT-TEXT"

    class BrokenTokenizer(FakeRawTokenizer):
        def encode(self, text: str, *, add_special_tokens: bool = True) -> Any:
            raise RuntimeError(f"{secret} {text}")

        def decode(self, ids: Sequence[int], *, skip_special_tokens: bool = True) -> str:
            raise RuntimeError(secret)

    adapter = BgeTokenizerAdapter(BrokenTokenizer())
    with pytest.raises(EmbeddingError) as count_error:
        adapter.count_tokens(secret)
    assert "RuntimeError" in str(count_error.value)
    assert secret not in str(count_error.value)

    with pytest.raises(EmbeddingError) as truncate_error:
        adapter.truncate_to_tokens(secret, 5)
    assert "RuntimeError" in str(truncate_error.value)
    assert secret not in str(truncate_error.value)


def test_wrapper_lazy_load_uses_pinned_repo_revision_cache_and_threads(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    settings = make_settings(monkeypatch, tmp_path)
    download_calls: list[dict[str, Any]] = []
    model_calls: list[dict[str, Any]] = []
    tokenizer_calls: list[Path] = []
    created_models: list[FakeModel] = []

    def fake_download(**kwargs: Any) -> str:
        download_calls.append(kwargs)
        return "/fake/snapshot/bge"

    def fake_model_factory(**kwargs: Any) -> FakeModel:
        model_calls.append(kwargs)
        model = FakeModel()
        created_models.append(model)
        return model

    def fake_tokenizer_factory(snapshot_path: Path) -> FakeRawTokenizer:
        tokenizer_calls.append(snapshot_path)
        return FakeRawTokenizer()

    wrapper = BgeEmbeddingWrapper(
        settings,
        batch_size=2,
        snapshot_downloader=fake_download,
        model_factory=fake_model_factory,
        tokenizer_factory=fake_tokenizer_factory,
    )
    assert download_calls == []
    assert model_calls == []
    assert tokenizer_calls == []
    assert wrapper.batch_size == 2

    vector = wrapper.embed_text("hello pinned model")
    assert len(vector) == EMBEDDING_DIMENSION
    assert all(math.isfinite(value) for value in vector)
    assert sum(value * value for value in vector) > 0.0

    assert download_calls == [
        {
            "repo_id": BGE_ONNX_REPO,
            "revision": BGE_MODEL_REVISION,
            "cache_dir": str(settings.model_cache_dir),
            "allow_patterns": list(BGE_ALLOW_PATTERNS),
        }
    ]
    assert model_calls == [
        {
            "model_name": BGE_MODEL_ID,
            "cache_dir": str(settings.model_cache_dir),
            "threads": 2,
            "specific_model_path": "/fake/snapshot/bge",
        }
    ]
    assert tokenizer_calls == [Path("/fake/snapshot/bge")]
    assert len(created_models) == 1
    assert created_models[0].calls == [(["hello pinned model"], 1)]

    adapter = wrapper.tokenizer
    assert isinstance(adapter, BgeTokenizerAdapter)
    assert adapter.count_tokens("hello world") == 4
    assert len(download_calls) == 1
    assert len(model_calls) == 1
    assert len(tokenizer_calls) == 1
    assert len(created_models[0].calls) == 1


def test_wrapper_batches_inputs_and_preserves_order() -> None:
    batches: list[list[str]] = []

    def fake_embed(batch: Sequence[str]) -> list[list[float]]:
        batches.append(list(batch))
        return [vector_for(text) for text in batch]

    wrapper = BgeEmbeddingWrapper(
        batch_size=2,
        embed_batch_fn=fake_embed,
        tokenizer=fake_tokenizer(),
    )
    texts = ["alpha", "bb", "ccc", "dddd", "eeeee"]
    vectors = wrapper.embed_texts(texts)
    assert batches == [["alpha", "bb"], ["ccc", "dddd"], ["eeeee"]]
    assert len(vectors) == len(texts)
    for text, vector in zip(texts, vectors, strict=True):
        assert vector == vector_for(text)
        assert len(vector) == 384
    assert wrapper.embed_text("single") == vector_for("single")
    assert batches[-1] == ["single"]
    assert wrapper.tokenizer.count_tokens("one two") == 4


def test_wrapper_input_validation_rejects_empty_or_blank_inputs() -> None:
    wrapper = BgeEmbeddingWrapper(
        embed_batch_fn=lambda batch: [vector_for(text) for text in batch],
        tokenizer=fake_tokenizer(),
    )
    for bad in (
        [],
        ["valid text", ""],
        ["valid text", "   \t\n"],
        ["valid text", 123],
        "not a sequence but a string",
        None,
    ):
        with pytest.raises(EmbeddingInputError):
            wrapper.embed_texts(bad)  # type: ignore[arg-type]
    for bad_text in ("", "   ", "\n\t", 123, None):
        with pytest.raises(EmbeddingInputError):
            wrapper.embed_text(bad_text)  # type: ignore[arg-type]


def test_wrapper_output_validation_rejects_bad_vectors() -> None:
    cases: list[Any] = [
        None,
        "not-a-vector-list",
        [],  # wrong count for one input
        [[0.0] * 383],  # wrong dimension
        [[0.0] * 384],  # zero vector
        [[float("nan")] + [1.0] * 383],
        [[float("inf")] + [1.0] * 383],
        [["x"] + [1.0] * 383],
        [["x"] * 384],
        [object()],
    ]
    for bad_output in cases:
        wrapper = BgeEmbeddingWrapper(
            embed_batch_fn=lambda _batch, output=bad_output: output,
            tokenizer=fake_tokenizer(),
        )
        with pytest.raises(EmbeddingOutputError):
            wrapper.embed_text("valid input text")


def test_wrapper_output_count_mismatch_across_batch() -> None:
    def wrong_count(batch: Sequence[str]) -> list[list[float]]:
        return [vector_for(batch[0])]  # returns 1 vector for 2 inputs

    wrapper = BgeEmbeddingWrapper(
        batch_size=2,
        embed_batch_fn=wrong_count,
        tokenizer=fake_tokenizer(),
    )
    with pytest.raises(EmbeddingOutputError):
        wrapper.embed_texts(["first input", "second input"])


def test_wrapper_inference_errors_are_typed_and_do_not_echo_input() -> None:
    secret = "SENSITIVE-DOCUMENT-CONTENT"
    wrapper = BgeEmbeddingWrapper(
        embed_batch_fn=lambda _batch: (_ for _ in ()).throw(RuntimeError(secret)),
        tokenizer=fake_tokenizer(),
    )
    with pytest.raises(EmbeddingError) as inference_error:
        wrapper.embed_text(secret)
    assert "inference failed (RuntimeError)" in str(inference_error.value)
    assert secret not in str(inference_error.value)


def test_wrapper_load_failures_are_loud_typed_and_sanitized(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    secret = "SENSITIVE-MODEL-PATH-OR-CONTENT"
    settings = make_settings(monkeypatch, tmp_path)

    def fail_download(**kwargs: Any) -> str:
        raise RuntimeError(secret)

    wrapper = BgeEmbeddingWrapper(
        settings,
        snapshot_downloader=fail_download,
        model_factory=lambda **kwargs: FakeModel(),
        tokenizer_factory=lambda path: FakeRawTokenizer(),
    )
    with pytest.raises(EmbeddingLoadError) as download_error:
        wrapper.embed_text("valid input")
    assert "RuntimeError" in str(download_error.value)
    assert secret not in str(download_error.value)

    wrapper = BgeEmbeddingWrapper(
        settings,
        snapshot_downloader=lambda **kwargs: "/fake/snapshot",
        model_factory=lambda **kwargs: (_ for _ in ()).throw(RuntimeError(secret)),
        tokenizer_factory=lambda path: FakeRawTokenizer(),
    )
    with pytest.raises(EmbeddingLoadError) as model_error:
        _ = wrapper.tokenizer
    assert "RuntimeError" in str(model_error.value)
    assert secret not in str(model_error.value)

    wrapper = BgeEmbeddingWrapper(
        settings,
        snapshot_downloader=lambda **kwargs: "/fake/snapshot",
        model_factory=lambda **kwargs: FakeModel(),
        tokenizer_factory=lambda path: (_ for _ in ()).throw(RuntimeError(secret)),
    )
    with pytest.raises(EmbeddingLoadError) as tokenizer_error:
        wrapper.embed_text("valid input")
    assert "RuntimeError" in str(tokenizer_error.value)
    assert secret not in str(tokenizer_error.value)


def test_wrapper_rejects_model_configuration_drift(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    for override in (
        {"BGE_MODEL_ID": "other/model"},
        {"BGE_MODEL_REVISION": "deadbeef" * 5},
    ):
        settings = make_settings(monkeypatch, tmp_path, **override)
        loader_called = False

        def fake_download(**kwargs: Any) -> str:
            nonlocal loader_called
            loader_called = True
            return "/fake/snapshot"

        with pytest.raises(EmbeddingLoadError, match="pinned"):
            BgeEmbeddingWrapper(
                settings,
                snapshot_downloader=fake_download,
                model_factory=lambda **kwargs: FakeModel(),
                tokenizer_factory=lambda path: FakeRawTokenizer(),
            )
        assert loader_called is False


def test_wrapper_configuration_validation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    for bad_batch in (0, -1, MAX_BATCH_SIZE + 1, True):
        with pytest.raises(EmbeddingConfigurationError):
            BgeEmbeddingWrapper(
                embed_batch_fn=lambda batch: [],
                tokenizer=fake_tokenizer(),
                batch_size=bad_batch,  # type: ignore[arg-type]
            )
    with pytest.raises(EmbeddingConfigurationError):
        BgeEmbeddingWrapper()
    with pytest.raises(EmbeddingConfigurationError):
        BgeEmbeddingWrapper(
            embed_batch_fn=lambda batch: [],
            tokenizer=None,
        )
    with pytest.raises(EmbeddingConfigurationError):
        BgeEmbeddingWrapper(
            embed_batch_fn=None,
            tokenizer=fake_tokenizer(),
        )
    settings = make_settings(monkeypatch, tmp_path)
    wrapper = BgeEmbeddingWrapper(settings)
    assert wrapper.batch_size == 32

    max_batch_wrapper = BgeEmbeddingWrapper(
        embed_batch_fn=lambda batch: [vector_for(text) for text in batch],
        tokenizer=fake_tokenizer(),
        batch_size=MAX_BATCH_SIZE,
    )
    assert max_batch_wrapper.batch_size == MAX_BATCH_SIZE
    assert len(max_batch_wrapper.embed_text("max batch boundary")) == 384


def test_wrapper_lazy_load_is_thread_safe(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    settings = make_settings(monkeypatch, tmp_path)
    load_counts = {"download": 0, "model": 0, "tokenizer": 0}
    count_lock = threading.Lock()

    def fake_download(**kwargs: Any) -> str:
        with count_lock:
            load_counts["download"] += 1
        threading.Event().wait(0.05)
        return "/fake/snapshot"

    def fake_model_factory(**kwargs: Any) -> FakeModel:
        with count_lock:
            load_counts["model"] += 1
        return FakeModel()

    def fake_tokenizer_factory(path: Path) -> FakeRawTokenizer:
        with count_lock:
            load_counts["tokenizer"] += 1
        return FakeRawTokenizer()

    wrapper = BgeEmbeddingWrapper(
        settings,
        snapshot_downloader=fake_download,
        model_factory=fake_model_factory,
        tokenizer_factory=fake_tokenizer_factory,
    )
    worker_count = 4
    barrier = threading.Barrier(worker_count)

    def worker(index: int) -> list[float]:
        barrier.wait(timeout=5)
        return wrapper.embed_text(f"threaded input {index}")

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        results = list(executor.map(worker, range(worker_count)))

    assert load_counts == {"download": 1, "model": 1, "tokenizer": 1}
    assert len(results) == worker_count
    for index, vector in enumerate(results):
        assert vector == vector_for(f"threaded input {index}")
        assert len(vector) == 384
