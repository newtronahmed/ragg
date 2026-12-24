"""Unit tests for the pure in-memory ingestion pipeline orchestrator."""

from __future__ import annotations

import ast
import math
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from app.ingestion import pipeline as pipeline_module
from app.ingestion.chunking import ChunkingResult
from app.ingestion.embedding import (
    EmbeddingConfigurationError,
    EmbeddingOutputError,
)
from app.ingestion.entities import (
    EntityOutputError,
    ExtractedEntity,
    normalize_entity,
)
from app.ingestion.model_config import GLINER_LABEL_TO_TYPE
from app.ingestion.parsers import (
    DOCX_MEDIA_TYPE,
    PLAIN_TEXT_MEDIA_TYPE,
    CorruptDocumentError,
    NoExtractableTextError,
    UnsupportedFileTypeError,
)
from app.ingestion.pipeline import (
    EMBEDDING_DIMENSION,
    EmptyChunkOutputError,
    IngestionPipeline,
    PipelineChunk,
    PipelineConfigurationError,
    PipelineDependencyError,
    PipelineEntityRow,
    PipelineInputError,
    PipelineOutputError,
    PipelinePermanentError,
    run_pipeline,
)

ROOT_DIR = Path(__file__).resolve().parents[3]
FIXTURES_DIR = ROOT_DIR / "tests" / "fixtures" / "ingestion"
PDF_MEDIA_TYPE = "application/pdf"

DOCUMENT_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
ATTEMPT_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")

DEFAULT_MARKERS: tuple[tuple[str, str], ...] = (
    ("Acme Corporation", "organizations"),
    ("Beta Supplies Ltd", "organizations"),
    ("Acme Synthetic Corp", "organizations"),
    ("Beta Fixture Ltd", "organizations"),
    ("March 14, 2026", "dates"),
    ("$12,500.00 USD", "monetary_values"),
    ("PRD-1001", "reference_ids"),
    ("SKU-PDF-303", "reference_ids"),
    ("SKU-DOCX-42", "reference_ids"),
    ("ACME-PLAIN-001", "reference_ids"),
    ("SKU-PLAIN-7", "reference_ids"),
    ("LONG-MARKER-START", "reference_ids"),
)


class FakeTokenizer:
    def count_tokens(self, text: str) -> int:
        return len(text.split())

    def truncate_to_tokens(self, text: str, max_tokens: int) -> str:
        words = text.split()
        if len(words) <= max_tokens:
            return text
        return " ".join(words[:max_tokens])


class FakeEmbedder:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        text_list = list(texts)
        self.calls.append(text_list)
        vectors: list[list[float]] = []
        for text in text_list:
            vector = [0.0] * EMBEDDING_DIMENSION
            vector[0] = float(len(text))
            vector[1] = float(sum(ord(char) for char in text) % 97) or 1.0
            vectors.append(vector)
        return vectors


class FakeExtractor:
    def __init__(
        self,
        markers: Sequence[tuple[str, str]] = DEFAULT_MARKERS,
        *,
        reverse: bool = False,
    ) -> None:
        self.markers = tuple(markers)
        self.reverse = reverse
        self.calls: list[str] = []

    def extract_entities(self, content: str) -> Sequence[ExtractedEntity]:
        self.calls.append(content)
        entities: list[ExtractedEntity] = []
        for raw, entity_type in self.markers:
            start = content.find(raw)
            if start < 0:
                continue
            entities.append(
                ExtractedEntity(
                    type=entity_type,
                    raw_text=raw,
                    normalized=normalize_entity(entity_type, raw),
                    start_offset=start,
                    end_offset=start + len(raw),
                )
            )
        if self.reverse:
            entities.reverse()
        return entities


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES_DIR / name).read_bytes()


def make_pipeline(
    *,
    target_tokens: int = 100,
    overlap_ratio: float = 0.15,
    embedding_max_tokens: int = 512,
    min_extractable_text_chars: int = 20,
    extractor: Any = None,
    embedder: Any = None,
) -> tuple[IngestionPipeline, FakeEmbedder, FakeExtractor]:
    fake_embedder = embedder if embedder is not None else FakeEmbedder()
    fake_extractor = extractor if extractor is not None else FakeExtractor()
    pipeline = IngestionPipeline(
        tokenizer=FakeTokenizer(),
        embedder=fake_embedder,
        extractor=fake_extractor,
        min_extractable_text_chars=min_extractable_text_chars,
        target_tokens=target_tokens,
        overlap_ratio=overlap_ratio,
        embedding_max_tokens=embedding_max_tokens,
    )
    return pipeline, fake_embedder, fake_extractor


def assert_valid_chunk(chunk: PipelineChunk) -> None:
    assert isinstance(chunk, PipelineChunk)
    assert isinstance(chunk.chunk_id, uuid.UUID)
    assert chunk.document_id == DOCUMENT_ID
    assert chunk.document_name
    assert chunk.content
    assert len(chunk.embedding) == EMBEDDING_DIMENSION
    assert all(math.isfinite(value) for value in chunk.embedding)
    assert sum(value * value for value in chunk.embedding) > 0.0
    assert chunk.content_token_count <= 600
    assert chunk.warning_count == len(chunk.warnings)
    assert chunk.embedding_text_truncated == ("embedding_text_truncated" in chunk.warnings)
    assert set(chunk.entities) == set(GLINER_LABEL_TO_TYPE.values())


def test_plain_text_fixture_pipeline_chunks_entities_and_stats() -> None:
    pipeline, embedder, extractor = make_pipeline()
    data = fixture_bytes("plain_text.txt")
    result = pipeline.process(
        data,
        PLAIN_TEXT_MEDIA_TYPE,
        document_id=DOCUMENT_ID,
        attempt_id=ATTEMPT_ID,
        document_name="plain.txt",
    )
    assert len(result.chunks) == 1
    chunk = result.chunks[0]
    assert_valid_chunk(chunk)
    assert chunk.page_number is None
    assert chunk.locator == {"type": "paragraphs", "start": 1, "end": 4}
    assert chunk.embedding_text == chunk.content
    assert chunk.warnings == ()
    assert chunk.content_token_count <= 100
    assert embedder.calls == [[chunk.embedding_text]]
    assert extractor.calls == [chunk.content]
    assert result.stats.media_type == PLAIN_TEXT_MEDIA_TYPE
    assert result.stats.source_bytes == len(data)
    assert result.stats.segment_count == 4
    assert result.stats.chunk_count == 1
    assert result.stats.entity_count == len(result.entity_rows)
    assert result.warning_counts == {}
    assert result.warning_count == 0
    assert result.truncation_warning_count == 0

    assert len(result.entity_rows) == 2
    assert [row.raw_text for row in result.entity_rows] == ["ACME-PLAIN-001", "SKU-PLAIN-7"]
    assert all(row.type == "reference_ids" for row in result.entity_rows)
    assert all(row.normalized is None for row in result.entity_rows)
    assert all(row.chunk_id == chunk.chunk_id for row in result.entity_rows)
    assert all(
        chunk.content[row.start_offset : row.end_offset] == row.raw_text
        for row in result.entity_rows
    )
    assert [item["raw_text"] for item in chunk.entities["reference_ids"]] == [
        "ACME-PLAIN-001",
        "SKU-PLAIN-7",
    ]
    assert chunk.entities["organizations"] == []
    assert chunk.entities["dates"] == []
    assert chunk.entities["monetary_values"] == []

    rerun = pipeline.process(
        data,
        PLAIN_TEXT_MEDIA_TYPE,
        document_id=DOCUMENT_ID,
        attempt_id=ATTEMPT_ID,
        document_name="plain.txt",
    )
    assert rerun == result
    assert rerun.chunks[0].chunk_id == chunk.chunk_id


def test_pdf_fixtures_preserve_observed_pages_and_locators() -> None:
    pipeline, embedder, _ = make_pipeline(target_tokens=100)
    single_data = fixture_bytes("text_single_page.pdf")
    single = pipeline.process(
        single_data,
        PDF_MEDIA_TYPE,
        document_id=DOCUMENT_ID,
        attempt_id=ATTEMPT_ID,
        document_name="single.pdf",
    )
    assert len(single.chunks) == 1
    single_chunk = single.chunks[0]
    assert_valid_chunk(single_chunk)
    assert single_chunk.page_number == 1
    assert single_chunk.locator == {"type": "page", "page": 1}
    assert "PDF-SINGLE-MARKER" in single_chunk.content
    assert single.stats.media_type == PDF_MEDIA_TYPE
    assert single.stats.segment_count == 1
    assert [(row.type, row.raw_text) for row in single.entity_rows] == [
        ("reference_ids", "PRD-1001")
    ]

    multi_pipeline, multi_embedder, _ = make_pipeline(target_tokens=8)
    multi_data = fixture_bytes("text_multi_page.pdf")
    multi = multi_pipeline.process(
        multi_data,
        PDF_MEDIA_TYPE,
        document_id=DOCUMENT_ID,
        attempt_id=ATTEMPT_ID,
        document_name="multi.pdf",
    )
    assert len(multi.chunks) >= 3
    assert [chunk.page_number for chunk in multi.chunks] == sorted(
        chunk.page_number for chunk in multi.chunks if chunk.page_number is not None
    )
    assert set(chunk.page_number for chunk in multi.chunks) == {1, 2, 3}
    for chunk in multi.chunks:
        assert_valid_chunk(chunk)
        assert chunk.page_number is not None
        assert chunk.locator == {"type": "page", "page": chunk.page_number}
        if chunk.page_number == 1:
            assert "PDF-PAGE-TWO-MARKER" not in chunk.content
            assert "PDF-PAGE-THREE-MARKER" not in chunk.content
        elif chunk.page_number == 2:
            assert "PDF-PAGE-ONE-MARKER" not in chunk.content
            assert "PDF-PAGE-THREE-MARKER" not in chunk.content
        else:
            assert "PDF-PAGE-ONE-MARKER" not in chunk.content
            assert "PDF-PAGE-TWO-MARKER" not in chunk.content
    assert multi.stats.segment_count == 3
    assert multi.stats.chunk_count == len(multi.chunks)
    assert multi_embedder.calls == [[chunk.embedding_text for chunk in multi.chunks]]
    dates = [row for row in multi.entity_rows if row.type == "dates"]
    assert dates and all(row.normalized == {"date": "2026-03-14"} for row in dates)
    assert {row.type for row in multi.entity_rows} >= {
        "organizations",
        "dates",
        "reference_ids",
    }
    multi_rerun = multi_pipeline.process(
        multi_data,
        PDF_MEDIA_TYPE,
        document_id=DOCUMENT_ID,
        attempt_id=ATTEMPT_ID,
        document_name="multi.pdf",
    )
    assert multi_rerun == multi


def test_docx_fixture_paragraph_locator_and_entity_flattening() -> None:
    pipeline, embedder, _ = make_pipeline(target_tokens=100)
    data = fixture_bytes("docx_prose.docx")
    result = pipeline.process(
        data,
        DOCX_MEDIA_TYPE,
        document_id=DOCUMENT_ID,
        attempt_id=ATTEMPT_ID,
        document_name="docx.docx",
    )
    assert len(result.chunks) == 1
    chunk = result.chunks[0]
    assert_valid_chunk(chunk)
    assert chunk.page_number is None
    assert chunk.locator == {"type": "paragraphs", "start": 1, "end": 5}
    assert chunk.embedding_text == chunk.content
    assert result.stats.media_type == DOCX_MEDIA_TYPE
    assert result.stats.segment_count == 5
    assert result.stats.chunk_count == 1
    assert embedder.calls == [[chunk.embedding_text]]

    by_type: dict[str, list[PipelineEntityRow]] = {}
    for row in result.entity_rows:
        assert row.chunk_id == chunk.chunk_id
        assert chunk.content[row.start_offset : row.end_offset] == row.raw_text
        by_type.setdefault(row.type, []).append(row)
    assert [row.raw_text for row in by_type["organizations"]] == ["Acme Synthetic Corp"]
    assert by_type["organizations"][0].normalized is None
    assert [row.raw_text for row in by_type["dates"]] == ["March 14, 2026"]
    assert by_type["dates"][0].normalized == {"date": "2026-03-14"}
    assert [row.raw_text for row in by_type["reference_ids"]] == ["SKU-DOCX-42"]
    assert by_type["reference_ids"][0].normalized is None
    assert "monetary_values" not in by_type
    assert chunk.entities["dates"] == [
        {
            "raw_text": "March 14, 2026",
            "normalized": {"date": "2026-03-14"},
            "start_offset": by_type["dates"][0].start_offset,
            "end_offset": by_type["dates"][0].end_offset,
        }
    ]
    assert result.stats.entity_count == len(result.entity_rows) == 3


def test_entity_flattening_sorts_and_dedupes_deterministically() -> None:
    class OddExtractor:
        def extract_entities(self, content: str) -> Sequence[ExtractedEntity]:
            alpha = content.index("Alpha")
            beta = content.index("Beta")
            gamma = content.index("Gamma")
            return [
                ExtractedEntity(
                    type="reference_ids",
                    raw_text="Gamma",
                    normalized=None,
                    start_offset=gamma,
                    end_offset=gamma + 5,
                ),
                ExtractedEntity(
                    type="reference_ids",
                    raw_text="Alpha",
                    normalized=None,
                    start_offset=alpha,
                    end_offset=alpha + 5,
                ),
                ExtractedEntity(
                    type="reference_ids",
                    raw_text="Alpha",
                    normalized=None,
                    start_offset=alpha,
                    end_offset=alpha + 5,
                ),
                ExtractedEntity(
                    type="organizations",
                    raw_text="Beta",
                    normalized=None,
                    start_offset=beta,
                    end_offset=beta + 4,
                ),
            ]

    pipeline, _, _ = make_pipeline(extractor=OddExtractor(), min_extractable_text_chars=5)
    result = pipeline.process(
        b"Alpha Beta Gamma",
        PLAIN_TEXT_MEDIA_TYPE,
        document_id=DOCUMENT_ID,
        attempt_id=ATTEMPT_ID,
        document_name="tags.txt",
    )
    assert [(row.raw_text, row.type) for row in result.entity_rows] == [
        ("Alpha", "reference_ids"),
        ("Beta", "organizations"),
        ("Gamma", "reference_ids"),
    ]
    chunk = result.chunks[0]
    assert [item["raw_text"] for item in chunk.entities["reference_ids"]] == ["Alpha", "Gamma"]
    assert [item["raw_text"] for item in chunk.entities["organizations"]] == ["Beta"]
    assert result.stats.entity_count == 3


def test_long_prose_fixture_truncation_warnings_are_counted() -> None:
    pipeline, embedder, _ = make_pipeline(
        target_tokens=600,
        overlap_ratio=0.0,
        embedding_max_tokens=512,
    )
    data = fixture_bytes("long_prose.txt")
    result = pipeline.process(
        data,
        PLAIN_TEXT_MEDIA_TYPE,
        document_id=DOCUMENT_ID,
        attempt_id=ATTEMPT_ID,
        document_name="long.txt",
    )
    assert len(result.chunks) >= 2
    truncated_chunks = [chunk for chunk in result.chunks if chunk.embedding_text_truncated]
    assert truncated_chunks
    assert result.truncation_warning_count == len(truncated_chunks)
    assert result.warning_counts["embedding_text_truncated"] == len(truncated_chunks)
    assert result.warning_count == sum(result.warning_counts.values())
    for chunk in result.chunks:
        assert_valid_chunk(chunk)
        assert chunk.content_token_count <= 600
        if chunk.embedding_text_truncated:
            assert len(chunk.content.split()) > 512
            assert len(chunk.embedding_text.split()) <= 512
            assert chunk.embedding_text != chunk.content
            assert chunk.warnings == ("embedding_text_truncated",)
        else:
            assert chunk.embedding_text == chunk.content
            assert chunk.warnings == ()
    assert embedder.calls == [[chunk.embedding_text for chunk in result.chunks]]
    combined_words = " ".join(" ".join(chunk.content.split()) for chunk in result.chunks)
    assert combined_words == " ".join(data.decode("utf-8").split())


def test_scanned_corrupt_and_unsupported_fail_typed_before_dependencies() -> None:
    pipeline, embedder, extractor = make_pipeline()
    with pytest.raises(NoExtractableTextError, match="no extractable text"):
        pipeline.process(
            fixture_bytes("image_only.pdf"),
            PDF_MEDIA_TYPE,
            document_id=DOCUMENT_ID,
            attempt_id=ATTEMPT_ID,
            document_name="scanned.pdf",
        )
    with pytest.raises(CorruptDocumentError):
        pipeline.process(
            fixture_bytes("corrupt.pdf"),
            PDF_MEDIA_TYPE,
            document_id=DOCUMENT_ID,
            attempt_id=ATTEMPT_ID,
            document_name="corrupt.pdf",
        )
    with pytest.raises(CorruptDocumentError):
        pipeline.process(
            b"not a docx archive",
            DOCX_MEDIA_TYPE,
            document_id=DOCUMENT_ID,
            attempt_id=ATTEMPT_ID,
            document_name="corrupt.docx",
        )
    with pytest.raises(UnsupportedFileTypeError):
        pipeline.process(
            b"some bytes",
            "image/png",
            document_id=DOCUMENT_ID,
            attempt_id=ATTEMPT_ID,
            document_name="image.png",
        )
    assert embedder.calls == []
    assert extractor.calls == []


def test_empty_chunk_output_is_permanent_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pipeline, embedder, extractor = make_pipeline()

    def fake_chunk_document(*args: Any, **kwargs: Any) -> ChunkingResult:
        return ChunkingResult(chunks=(), truncated_chunk_count=0)

    monkeypatch.setattr(pipeline_module, "chunk_document", fake_chunk_document)
    with pytest.raises(EmptyChunkOutputError) as error:
        pipeline.process(
            fixture_bytes("plain_text.txt"),
            PLAIN_TEXT_MEDIA_TYPE,
            document_id=DOCUMENT_ID,
            attempt_id=ATTEMPT_ID,
            document_name="plain.txt",
        )
    assert isinstance(error.value, PipelinePermanentError)
    assert "no chunks" in str(error.value)
    assert embedder.calls == []
    assert extractor.calls == []


def test_min_extractable_text_chars_configuration_is_injected() -> None:
    data = b"Short but usable text."
    strict, embedder, extractor = make_pipeline(min_extractable_text_chars=100)
    with pytest.raises(NoExtractableTextError, match="no extractable text"):
        strict.process(
            data,
            PLAIN_TEXT_MEDIA_TYPE,
            document_id=DOCUMENT_ID,
            attempt_id=ATTEMPT_ID,
            document_name="short.txt",
        )
    assert embedder.calls == []
    assert extractor.calls == []

    lenient, lenient_embedder, _ = make_pipeline(min_extractable_text_chars=5)
    result = lenient.process(
        data,
        PLAIN_TEXT_MEDIA_TYPE,
        document_id=DOCUMENT_ID,
        attempt_id=ATTEMPT_ID,
        document_name="short.txt",
    )
    assert len(result.chunks) == 1
    assert result.chunks[0].content == data.decode("utf-8")
    assert len(lenient_embedder.calls) == 1


def test_dependency_and_output_errors_are_typed_and_sanitized() -> None:
    secret = "SENSITIVE-DOCUMENT-CONTENT-MARKER"
    data = b"Enough words for a pipeline text input here."

    class RaisingEmbedder:
        def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
            raise RuntimeError(f"{secret} {texts}")

    pipeline, _, _ = make_pipeline(embedder=RaisingEmbedder())
    with pytest.raises(PipelineDependencyError) as embed_error:
        pipeline.process(
            data,
            PLAIN_TEXT_MEDIA_TYPE,
            document_id=DOCUMENT_ID,
            attempt_id=ATTEMPT_ID,
            document_name="doc.txt",
        )
    assert "embedding failed (RuntimeError)" in str(embed_error.value)
    assert secret not in str(embed_error.value)

    class RaisingExtractor:
        def extract_entities(self, content: str) -> Sequence[ExtractedEntity]:
            raise RuntimeError(f"{secret} {content}")

    pipeline, _, _ = make_pipeline(extractor=RaisingExtractor())
    with pytest.raises(PipelineDependencyError) as extract_error:
        pipeline.process(
            data,
            PLAIN_TEXT_MEDIA_TYPE,
            document_id=DOCUMENT_ID,
            attempt_id=ATTEMPT_ID,
            document_name="doc.txt",
        )
    assert "entity extraction failed (RuntimeError)" in str(extract_error.value)
    assert secret not in str(extract_error.value)

    bad_embeddings: list[Any] = [
        None,
        "not vectors",
        {},
        [],
        [[0.0] * 383],
        [[0.0] * 384],
        [[float("nan")] + [1.0] * 383],
        [[float("inf")] + [1.0] * 383],
        [["x"] * 384],
        [{index: 1.0 for index in range(384)}],
        [object()],
    ]

    class FixedEmbedder:
        def __init__(self, result: Any) -> None:
            self.result = result

        def embed_texts(self, texts: Sequence[str]) -> Any:
            return self.result

    for bad in bad_embeddings:
        pipeline, _, _ = make_pipeline(embedder=FixedEmbedder(bad))
        with pytest.raises(PipelineOutputError):
            pipeline.process(
                data,
                PLAIN_TEXT_MEDIA_TYPE,
                document_id=DOCUMENT_ID,
                attempt_id=ATTEMPT_ID,
                document_name="doc.txt",
            )


def test_permanent_dependency_errors_map_to_permanent_pipeline_errors() -> None:
    data = b"Enough words for a pipeline text input here."

    class PermanentEmbedder:
        def __init__(self, error: Exception) -> None:
            self.error = error

        def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
            raise self.error

    for error in (
        EmbeddingOutputError("embedding contract broken"),
        EmbeddingConfigurationError("embedding config broken"),
    ):
        pipeline, _, _ = make_pipeline(embedder=PermanentEmbedder(error))
        with pytest.raises(PipelinePermanentError):
            pipeline.process(
                data,
                PLAIN_TEXT_MEDIA_TYPE,
                document_id=DOCUMENT_ID,
                attempt_id=ATTEMPT_ID,
                document_name="doc.txt",
            )

    class PermanentExtractor:
        def extract_entities(self, content: str) -> Sequence[ExtractedEntity]:
            raise EntityOutputError("entity contract broken")

    pipeline, _, _ = make_pipeline(extractor=PermanentExtractor())
    with pytest.raises(PipelinePermanentError):
        pipeline.process(
            data,
            PLAIN_TEXT_MEDIA_TYPE,
            document_id=DOCUMENT_ID,
            attempt_id=ATTEMPT_ID,
            document_name="doc.txt",
        )


def test_invalid_entity_outputs_raise_sanitized_output_error() -> None:
    data = b"Alpha text for entity validation."
    bad_entity_outputs: list[Any] = [
        None,
        "not entities",
        {"type": "organizations"},
        ["not-an-entity"],
        [
            ExtractedEntity(
                type="person",
                raw_text="Alpha",
                normalized=None,
                start_offset=0,
                end_offset=5,
            )
        ],
        [
            ExtractedEntity(
                type="organizations",
                raw_text="Alpha",
                normalized=None,
                start_offset=-1,
                end_offset=5,
            )
        ],
        [
            ExtractedEntity(
                type="organizations",
                raw_text="Alpha",
                normalized=None,
                start_offset=2,
                end_offset=4,
            )
        ],
        [
            ExtractedEntity(
                type="organizations",
                raw_text="Alpha",
                normalized="not-a-mapping",  # type: ignore[arg-type]
                start_offset=0,
                end_offset=5,
            )
        ],
        [
            ExtractedEntity(
                type="organizations",
                raw_text="Wrong",
                normalized=None,
                start_offset=0,
                end_offset=5,
            )
        ],
    ]

    class FixedExtractor:
        def __init__(self, result: Any) -> None:
            self.result = result

        def extract_entities(self, content: str) -> Any:
            return self.result

    for bad in bad_entity_outputs:
        pipeline, _, _ = make_pipeline(extractor=FixedExtractor(bad), min_extractable_text_chars=5)
        with pytest.raises(PipelineOutputError):
            pipeline.process(
                data,
                PLAIN_TEXT_MEDIA_TYPE,
                document_id=DOCUMENT_ID,
                attempt_id=ATTEMPT_ID,
                document_name="doc.txt",
            )


def test_configuration_and_input_validation() -> None:
    valid_kwargs: dict[str, Any] = {
        "tokenizer": FakeTokenizer(),
        "embedder": FakeEmbedder(),
        "extractor": FakeExtractor(),
    }
    invalid_configs = [
        {"min_extractable_text_chars": 0},
        {"min_extractable_text_chars": -1},
        {"min_extractable_text_chars": True},
        {"target_tokens": 0},
        {"target_tokens": -5},
        {"target_tokens": True},
        {"embedding_max_tokens": 0},
        {"embedding_max_tokens": -1},
        {"embedding_max_tokens": True},
        {"overlap_ratio": -0.1},
        {"overlap_ratio": 1.0},
        {"overlap_ratio": 1.5},
        {"overlap_ratio": float("nan")},
        {"overlap_ratio": float("inf")},
        {"overlap_ratio": True},
        {"target_tokens": 1, "overlap_ratio": 0.99},
    ]
    for bad in invalid_configs:
        with pytest.raises(PipelineConfigurationError):
            IngestionPipeline(**valid_kwargs, **bad)

    pipeline, embedder, extractor = make_pipeline()
    data = fixture_bytes("plain_text.txt")
    invalid_inputs = [
        (data.decode("utf-8"), PLAIN_TEXT_MEDIA_TYPE, DOCUMENT_ID, ATTEMPT_ID, "doc.txt"),
        (None, PLAIN_TEXT_MEDIA_TYPE, DOCUMENT_ID, ATTEMPT_ID, "doc.txt"),
        (data, None, DOCUMENT_ID, ATTEMPT_ID, "doc.txt"),
        (data, 123, DOCUMENT_ID, ATTEMPT_ID, "doc.txt"),
        (data, PLAIN_TEXT_MEDIA_TYPE, "not-a-uuid", ATTEMPT_ID, "doc.txt"),
        (data, PLAIN_TEXT_MEDIA_TYPE, DOCUMENT_ID, "not-a-uuid", "doc.txt"),
        (data, PLAIN_TEXT_MEDIA_TYPE, DOCUMENT_ID, ATTEMPT_ID, ""),
        (data, PLAIN_TEXT_MEDIA_TYPE, DOCUMENT_ID, ATTEMPT_ID, "   "),
        (data, PLAIN_TEXT_MEDIA_TYPE, DOCUMENT_ID, ATTEMPT_ID, 123),
    ]
    for bad_data, bad_media, document_id, attempt_id, name in invalid_inputs:
        with pytest.raises(PipelineInputError):
            pipeline.process(
                bad_data,  # type: ignore[arg-type]
                bad_media,  # type: ignore[arg-type]
                document_id=document_id,
                attempt_id=attempt_id,
                document_name=name,  # type: ignore[arg-type]
            )
    assert embedder.calls == []
    assert extractor.calls == []


def test_run_pipeline_wrapper_and_table_pdf_fixture() -> None:
    fake_embedder = FakeEmbedder()
    fake_extractor = FakeExtractor()
    result = run_pipeline(
        fixture_bytes("table_multicolumn.pdf"),
        PDF_MEDIA_TYPE,
        document_id=DOCUMENT_ID,
        attempt_id=ATTEMPT_ID,
        document_name="table.pdf",
        tokenizer=FakeTokenizer(),
        embedder=fake_embedder,
        extractor=fake_extractor,
        target_tokens=200,
    )
    assert len(result.chunks) == 1
    chunk = result.chunks[0]
    assert_valid_chunk(chunk)
    assert chunk.page_number == 1
    assert chunk.locator == {"type": "page", "page": 1}
    assert "TABLE-MULTICOLUMN-MARKER" in chunk.content
    assert result.stats.media_type == PDF_MEDIA_TYPE
    assert result.stats.entity_count == 0
    assert result.entity_rows == ()
    assert chunk.entities == {
        "organizations": [],
        "dates": [],
        "monetary_values": [],
        "reference_ids": [],
    }


def test_pipeline_module_has_no_db_storage_network_or_event_loop_imports() -> None:
    source = Path(pipeline_module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported_modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.append(node.module)
    forbidden_prefixes = (
        "sqlalchemy",
        "asyncpg",
        "psycopg",
        "boto3",
        "botocore",
        "httpx",
        "requests",
        "aiohttp",
        "socket",
        "asyncio",
        "celery",
        "redis",
        "app.core.db",
        "app.models",
        "app.storage",
        "app.workers",
    )
    for module_name in imported_modules:
        assert not module_name.startswith(forbidden_prefixes), module_name
    for forbidden in ("sqlalchemy", "boto3", "httpx", "requests", "asyncio"):
        assert forbidden not in source
