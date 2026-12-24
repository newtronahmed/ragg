"""Pure in-memory ingestion pipeline orchestration.

Composes parsers, token-aware chunking, embedding, and fixed-schema entity
extraction without any DB/SQLAlchemy/session/transaction/storage/network/event
loop work. Output dataclasses are frozen/ordered and deterministic for identical
inputs; mapping fields are copied defensively.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from app.ingestion.chunking import TokenizerProtocol, chunk_document
from app.ingestion.entities import (
    CANONICAL_ENTITY_TYPES,
    EntityConfigurationError,
    EntityInputError,
    EntityOutputError,
    ExtractedEntity,
)
from app.ingestion.model_config import EMBEDDING_DIMENSION, GLINER_LABEL_TO_TYPE
from app.ingestion.parsers import parse_document

_ENTITY_JSONB_TYPES = tuple(dict.fromkeys(GLINER_LABEL_TO_TYPE.values()))


class PipelineError(Exception):
    """Base class for typed, safe pipeline errors."""


class PipelineConfigurationError(PipelineError, ValueError):
    """Invalid pipeline configuration parameters."""


class PipelineInputError(PipelineError, ValueError):
    """Invalid pipeline input bytes/metadata."""


class PipelinePermanentError(PipelineError):
    """Permanent processing failure (do not retry)."""


class EmptyChunkOutputError(PipelinePermanentError):
    """Document yielded zero chunks; must not be marked indexed."""


class PipelineOutputError(PipelinePermanentError):
    """Dependency output shape/contract validation failed."""


class PipelineDependencyError(PipelineError):
    """Injected dependency failed with a sanitized error."""


class EmbeddingProtocol(Protocol):
    """Embedding operation injected into the pipeline."""

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]: ...


class EntityExtractorProtocol(Protocol):
    """Entity extraction operation injected into the pipeline."""

    def extract_entities(self, content: str) -> Sequence[ExtractedEntity]: ...


@dataclass(frozen=True)
class PipelineChunk:
    """Processed chunk ready for persistence (chunks/entities JSONB)."""

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_name: str
    content: str
    embedding_text: str
    embedding: tuple[float, ...]
    page_number: int | None
    locator: dict[str, Any]
    entities: dict[str, Any]
    content_token_count: int
    warnings: tuple[str, ...]

    @property
    def warning_count(self) -> int:
        return len(self.warnings)

    @property
    def embedding_text_truncated(self) -> bool:
        return "embedding_text_truncated" in self.warnings


@dataclass(frozen=True)
class PipelineEntityRow:
    """Flattened chunk_entities row linked to its chunk."""

    chunk_id: uuid.UUID
    type: str
    raw_text: str
    normalized: dict[str, Any] | None
    start_offset: int
    end_offset: int


@dataclass(frozen=True)
class PipelineStats:
    """Deterministic processing counts/statistics (no content or timings)."""

    media_type: str
    source_bytes: int
    segment_count: int
    chunk_count: int
    entity_count: int


@dataclass(frozen=True)
class PipelineResult:
    """Immutable/ordered pipeline result."""

    chunks: tuple[PipelineChunk, ...]
    entity_rows: tuple[PipelineEntityRow, ...]
    warning_counts: dict[str, int]
    stats: PipelineStats

    @property
    def warning_count(self) -> int:
        return sum(self.warning_counts.values())

    @property
    def truncation_warning_count(self) -> int:
        return self.warning_counts.get("embedding_text_truncated", 0)


def _normalize_uuid(value: uuid.UUID | str, field_name: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError) as exc:
        raise PipelineInputError(f"{field_name} must be a valid UUID") from exc


def _validate_embedding_output(
    raw_embeddings: Any,
    expected_count: int,
) -> list[tuple[float, ...]]:
    if raw_embeddings is None or isinstance(raw_embeddings, (str, bytes, Mapping)):
        raise PipelineOutputError("embedding output malformed")
    try:
        vectors = list(raw_embeddings)
    except Exception as exc:
        raise PipelineOutputError(f"embedding output malformed ({type(exc).__name__})") from None
    if len(vectors) != expected_count:
        raise PipelineOutputError("embedding output count mismatch")
    validated: list[tuple[float, ...]] = []
    for vector in vectors:
        if vector is None or isinstance(vector, (str, bytes, Mapping)):
            raise PipelineOutputError("embedding output malformed")
        try:
            values = tuple(float(value) for value in vector)
        except Exception as exc:
            raise PipelineOutputError(
                f"embedding output malformed ({type(exc).__name__})"
            ) from None
        if len(values) != EMBEDDING_DIMENSION:
            raise PipelineOutputError("embedding dimension mismatch")
        if any(not math.isfinite(value) for value in values):
            raise PipelineOutputError("embedding contains non-finite value")
        if sum(value * value for value in values) <= 0.0:
            raise PipelineOutputError("embedding vector is zero")
        validated.append(values)
    return validated


def _is_permanent_dependency_error(exc: Exception) -> bool:
    if isinstance(exc, (EntityConfigurationError, EntityInputError, EntityOutputError)):
        return True
    try:
        from app.ingestion.embedding import (
            EmbeddingConfigurationError,
            EmbeddingInputError,
            EmbeddingOutputError,
        )
    except Exception:
        return False
    return isinstance(
        exc,
        (EmbeddingConfigurationError, EmbeddingInputError, EmbeddingOutputError),
    )


def _dependency_error(stage: str, exc: Exception) -> PipelineError:
    message = f"{stage} failed ({type(exc).__name__})"
    if _is_permanent_dependency_error(exc):
        return PipelinePermanentError(message)
    return PipelineDependencyError(message)


def _validate_and_sort_entities(
    content: str,
    raw_entities: Any,
) -> tuple[ExtractedEntity, ...]:
    if raw_entities is None or isinstance(raw_entities, (str, bytes, Mapping)):
        raise PipelineOutputError("entity extractor output malformed")
    try:
        items = list(raw_entities)
    except Exception as exc:
        raise PipelineOutputError(
            f"entity extractor output malformed ({type(exc).__name__})"
        ) from None
    seen: dict[tuple[str, int, int, str], ExtractedEntity] = {}
    for item in items:
        if not isinstance(item, ExtractedEntity):
            raise PipelineOutputError("entity extractor output malformed")
        if item.type not in CANONICAL_ENTITY_TYPES:
            raise PipelineOutputError("entity output has unsupported type")
        if not isinstance(item.raw_text, str) or not item.raw_text:
            raise PipelineOutputError("entity output has invalid raw text")
        start = item.start_offset
        end = item.end_offset
        if (
            not isinstance(start, int)
            or isinstance(start, bool)
            or not isinstance(end, int)
            or isinstance(end, bool)
            or start < 0
            or end <= start
            or end > len(content)
        ):
            raise PipelineOutputError("entity output has invalid offsets")
        if content[start:end] != item.raw_text:
            raise PipelineOutputError("entity output offsets do not match content")
        if item.normalized is not None and not isinstance(item.normalized, Mapping):
            raise PipelineOutputError("entity output has invalid normalized value")
        normalized = dict(item.normalized) if item.normalized is not None else None
        entity = ExtractedEntity(
            type=item.type,
            raw_text=item.raw_text,
            normalized=normalized,
            start_offset=start,
            end_offset=end,
        )
        key = (entity.type, start, end, entity.raw_text)
        seen.setdefault(key, entity)
    entities = list(seen.values())
    entities.sort(
        key=lambda entity: (
            entity.start_offset,
            entity.end_offset,
            entity.type,
            entity.raw_text,
        )
    )
    return tuple(entities)


class IngestionPipeline:
    """Pure in-memory document -> chunks/embeddings/entities orchestrator."""

    def __init__(
        self,
        *,
        tokenizer: TokenizerProtocol,
        embedder: EmbeddingProtocol,
        extractor: EntityExtractorProtocol,
        min_extractable_text_chars: int = 20,
        target_tokens: int = 400,
        overlap_ratio: float = 0.15,
        embedding_max_tokens: int = 512,
    ) -> None:
        if (
            isinstance(min_extractable_text_chars, bool)
            or not isinstance(min_extractable_text_chars, int)
            or min_extractable_text_chars <= 0
        ):
            raise PipelineConfigurationError("min_extractable_text_chars must be greater than zero")
        if (
            isinstance(target_tokens, bool)
            or not isinstance(target_tokens, int)
            or target_tokens <= 0
        ):
            raise PipelineConfigurationError("target_tokens must be greater than zero")
        if (
            isinstance(embedding_max_tokens, bool)
            or not isinstance(embedding_max_tokens, int)
            or embedding_max_tokens <= 0
        ):
            raise PipelineConfigurationError("embedding_max_tokens must be greater than zero")
        if (
            not isinstance(overlap_ratio, (int, float))
            or isinstance(overlap_ratio, bool)
            or not math.isfinite(float(overlap_ratio))
            or not 0.0 <= float(overlap_ratio) < 1.0
        ):
            raise PipelineConfigurationError("overlap_ratio must be finite and in [0, 1)")
        if (
            float(overlap_ratio) > 0.0
            and round(target_tokens * float(overlap_ratio)) >= target_tokens
        ):
            raise PipelineConfigurationError("overlap tokens must be less than target_tokens")

        self._tokenizer = tokenizer
        self._embedder = embedder
        self._extractor = extractor
        self._min_extractable_text_chars = min_extractable_text_chars
        self._target_tokens = target_tokens
        self._overlap_ratio = float(overlap_ratio)
        self._embedding_max_tokens = embedding_max_tokens

    def process(
        self,
        data: bytes,
        media_type: str,
        *,
        document_id: uuid.UUID | str,
        attempt_id: uuid.UUID | str,
        document_name: str,
    ) -> PipelineResult:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise PipelineInputError("pipeline input data must be bytes")
        if not isinstance(media_type, str):
            raise PipelineInputError("pipeline media_type must be text")
        if not isinstance(document_name, str) or not document_name.strip():
            raise PipelineInputError("document_name must be non-empty text")
        document_uuid = _normalize_uuid(document_id, "document_id")
        attempt_uuid = _normalize_uuid(attempt_id, "attempt_id")
        raw_bytes = bytes(data)

        parsed = parse_document(
            raw_bytes,
            media_type,
            min_extractable_text_chars=self._min_extractable_text_chars,
        )
        chunking = chunk_document(
            parsed,
            document_id=document_uuid,
            attempt_id=attempt_uuid,
            tokenizer=self._tokenizer,
            target_tokens=self._target_tokens,
            overlap_ratio=self._overlap_ratio,
            embedding_max_tokens=self._embedding_max_tokens,
        )
        if not chunking.chunks:
            raise EmptyChunkOutputError("no chunks produced from document")

        embedding_texts = [chunk.embedding_text for chunk in chunking.chunks]
        try:
            raw_embeddings = self._embedder.embed_texts(embedding_texts)
        except Exception as exc:
            raise _dependency_error("embedding", exc) from None
        vectors = _validate_embedding_output(raw_embeddings, len(chunking.chunks))

        chunks: list[PipelineChunk] = []
        entity_rows: list[PipelineEntityRow] = []
        warning_counts: dict[str, int] = {}
        for source_chunk, vector in zip(chunking.chunks, vectors, strict=True):
            for warning in source_chunk.warnings:
                warning_counts[warning] = warning_counts.get(warning, 0) + 1
            try:
                raw_entities = self._extractor.extract_entities(source_chunk.content)
            except Exception as exc:
                raise _dependency_error("entity extraction", exc) from None
            entities = _validate_and_sort_entities(source_chunk.content, raw_entities)
            entities_jsonb: dict[str, Any] = {
                entity_type: [] for entity_type in _ENTITY_JSONB_TYPES
            }
            for entity in entities:
                normalized_jsonb = (
                    dict(entity.normalized) if entity.normalized is not None else None
                )
                normalized_row = dict(entity.normalized) if entity.normalized is not None else None
                entities_jsonb[entity.type].append(
                    {
                        "raw_text": entity.raw_text,
                        "normalized": normalized_jsonb,
                        "start_offset": entity.start_offset,
                        "end_offset": entity.end_offset,
                    }
                )
                entity_rows.append(
                    PipelineEntityRow(
                        chunk_id=source_chunk.chunk_id,
                        type=entity.type,
                        raw_text=entity.raw_text,
                        normalized=normalized_row,
                        start_offset=entity.start_offset,
                        end_offset=entity.end_offset,
                    )
                )
            chunks.append(
                PipelineChunk(
                    chunk_id=source_chunk.chunk_id,
                    document_id=document_uuid,
                    document_name=document_name,
                    content=source_chunk.content,
                    embedding_text=source_chunk.embedding_text,
                    embedding=vector,
                    page_number=source_chunk.page_number,
                    locator=dict(source_chunk.locator),
                    entities=entities_jsonb,
                    content_token_count=source_chunk.content_token_count,
                    warnings=source_chunk.warnings,
                )
            )

        stats = PipelineStats(
            media_type=parsed.media_type,
            source_bytes=len(raw_bytes),
            segment_count=len(parsed.segments),
            chunk_count=len(chunks),
            entity_count=len(entity_rows),
        )
        return PipelineResult(
            chunks=tuple(chunks),
            entity_rows=tuple(entity_rows),
            warning_counts=warning_counts,
            stats=stats,
        )


def run_pipeline(
    data: bytes,
    media_type: str,
    *,
    document_id: uuid.UUID | str,
    attempt_id: uuid.UUID | str,
    document_name: str,
    tokenizer: TokenizerProtocol,
    embedder: EmbeddingProtocol,
    extractor: EntityExtractorProtocol,
    min_extractable_text_chars: int = 20,
    target_tokens: int = 400,
    overlap_ratio: float = 0.15,
    embedding_max_tokens: int = 512,
) -> PipelineResult:
    """Functional convenience wrapper around IngestionPipeline."""
    pipeline = IngestionPipeline(
        tokenizer=tokenizer,
        embedder=embedder,
        extractor=extractor,
        min_extractable_text_chars=min_extractable_text_chars,
        target_tokens=target_tokens,
        overlap_ratio=overlap_ratio,
        embedding_max_tokens=embedding_max_tokens,
    )
    return pipeline.process(
        data,
        media_type,
        document_id=document_id,
        attempt_id=attempt_id,
        document_name=document_name,
    )
