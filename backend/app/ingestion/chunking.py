"""Token-aware prose chunking with page boundaries, overlap, and truncation metadata.

Chunking is pure: it consumes parser-observed segments and an injected tokenizer
protocol, never touches DB/storage/network, and never spans PDF pages. PDF pages
are chunked independently; DOCX/plain paragraph segments are grouped into
multi-paragraph chunks with ranged paragraph locators up to the token budget.
Chunk `content` preserves the observed text; `embedding_text` is truncated at
the embedding token ceiling with a warning flag/count when necessary (a
defensive path for callers whose content exceeds the configured window).
"""

from __future__ import annotations

import json
import math
import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Protocol

from app.ingestion.parsers import ParsedDocument, ParsedSegment

_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+|\n+")
_TRUNCATION_WARNING = "embedding_text_truncated"
CHUNK_ID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://ragg.local/chunk-id")


class TokenizerProtocol(Protocol):
    """Tokenizer operations required by chunking (implemented by bge adapter/fake)."""

    def count_tokens(self, text: str) -> int: ...

    def truncate_to_tokens(self, text: str, max_tokens: int) -> str: ...


@dataclass(frozen=True)
class TextChunk:
    """One deterministic chunk with full content and bounded embedding text."""

    chunk_id: uuid.UUID
    content: str
    embedding_text: str
    page_number: int | None
    locator: dict[str, Any]
    content_token_count: int
    embedding_text_truncated: bool
    warnings: tuple[str, ...]

    @property
    def warning_count(self) -> int:
        return len(self.warnings)


@dataclass(frozen=True)
class ChunkingResult:
    """Ordered chunk result plus aggregate warning metadata."""

    chunks: tuple[TextChunk, ...]
    truncated_chunk_count: int

    @property
    def warning_count(self) -> int:
        return sum(chunk.warning_count for chunk in self.chunks)


@dataclass(frozen=True)
class _ParagraphSpan:
    char_start: int
    char_end: int
    para_start: int
    para_end: int


@dataclass(frozen=True)
class _ChunkGroup:
    text: str
    page_number: int | None
    locator: dict[str, Any] | None
    paragraph_spans: tuple[_ParagraphSpan, ...]


@dataclass(frozen=True)
class _Unit:
    text: str
    token_count: int
    char_start: int
    char_end: int


@dataclass(frozen=True)
class _PackedChunk:
    content: str
    char_start: int
    char_end: int


def _normalize_uuid(value: uuid.UUID | str, field_name: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError(f"{field_name} must be a valid UUID") from exc


def _validate_parameters(
    target_tokens: int,
    overlap_ratio: float,
    embedding_max_tokens: int,
) -> int:
    if target_tokens <= 0:
        raise ValueError("target_tokens must be greater than zero")
    if embedding_max_tokens <= 0:
        raise ValueError("embedding_max_tokens must be greater than zero")
    if not math.isfinite(overlap_ratio) or not 0.0 <= overlap_ratio < 1.0:
        raise ValueError("overlap_ratio must be finite and in [0, 1)")
    overlap_tokens = round(target_tokens * overlap_ratio)
    if overlap_ratio > 0.0 and overlap_tokens >= target_tokens:
        raise ValueError("overlap tokens must be less than target_tokens")
    if overlap_tokens == 0:
        return 0
    return max(1, overlap_tokens)


def _sentence_span_ranges(text: str) -> list[tuple[int, int]]:
    """Return non-whitespace sentence/newline spans as character ranges into text."""
    ranges: list[tuple[int, int]] = []
    start = 0
    for match in _SENTENCE_BOUNDARY.finditer(text):
        cut = match.start()
        if cut > start:
            ranges.append((start, cut))
            start = cut
    if start < len(text):
        ranges.append((start, len(text)))
    return [(start, end) for start, end in ranges if text[start:end].strip()]


def _split_text_to_token_limit(
    text: str,
    max_tokens: int,
    tokenizer: TokenizerProtocol,
) -> list[str]:
    """Split text into ordered substrings each counted <= max_tokens without losing text.

    Binary search assumes token counts are roughly monotonic in prefix length;
    real BPE tokenizers can be non-monotonic at word boundaries, so the re-check
    loops below are the safety net that guarantees no piece exceeds the limit.
    """
    if not text:
        return []
    if tokenizer.count_tokens(text) <= max_tokens:
        return [text]

    pieces: list[str] = []
    remaining = text
    while remaining:
        if tokenizer.count_tokens(remaining) <= max_tokens:
            pieces.append(remaining)
            break
        low, high = 1, len(remaining)
        best = 0
        while low <= high:
            mid = (low + high) // 2
            if tokenizer.count_tokens(remaining[:mid]) <= max_tokens:
                best = mid
                low = mid + 1
            else:
                high = mid - 1
        cut = max(1, best)
        if cut > 1:
            window = remaining[:cut]
            last_whitespace = max(
                window.rfind(" "),
                window.rfind("\n"),
                window.rfind("\t"),
            )
            if last_whitespace > 0 and last_whitespace + 1 >= max(1, cut // 2):
                cut = last_whitespace + 1
        while cut > 1 and tokenizer.count_tokens(remaining[:cut]) > max_tokens:
            cut = max(1, cut // 2)
        piece = remaining[:cut]
        pieces.append(piece)
        remaining = remaining[cut:]
    return pieces


def _build_units(
    text: str,
    tokenizer: TokenizerProtocol,
    target_tokens: int,
) -> list[_Unit]:
    units: list[_Unit] = []
    for span_start, span_end in _sentence_span_ranges(text):
        span_text = text[span_start:span_end]
        span_tokens = tokenizer.count_tokens(span_text)
        if span_tokens <= target_tokens:
            units.append(
                _Unit(
                    text=span_text,
                    token_count=span_tokens,
                    char_start=span_start,
                    char_end=span_end,
                )
            )
            continue
        cursor = span_start
        for piece in _split_text_to_token_limit(span_text, target_tokens, tokenizer):
            piece_start = cursor
            piece_end = cursor + len(piece)
            cursor = piece_end
            if piece.strip():
                units.append(
                    _Unit(
                        text=piece,
                        token_count=tokenizer.count_tokens(piece),
                        char_start=piece_start,
                        char_end=piece_end,
                    )
                )
        if cursor != span_end:
            raise RuntimeError("oversized unit split did not preserve character spans")
    return units


def _suffix_start_offset(
    text: str,
    limit: int,
    tokenizer: TokenizerProtocol,
) -> int | None:
    """Return an index into stripped text such that text[offset:] fits limit tokens."""
    if limit <= 0 or not text:
        return None
    if tokenizer.count_tokens(text) <= limit:
        return 0
    low, high = 1, len(text)
    best = 0
    while low <= high:
        mid = (low + high) // 2
        if tokenizer.count_tokens(text[-mid:]) <= limit:
            best = mid
            low = mid + 1
        else:
            high = mid - 1
    if best <= 0:
        return None
    start = len(text) - best
    if start > 0 and not text[start - 1].isspace():
        next_space = re.search(r"\s", text[start:])
        if next_space is not None:
            start = start + next_space.end()
    while start < len(text) and text[start].isspace():
        start += 1
    if start >= len(text):
        return None
    candidate = text[start:]
    if tokenizer.count_tokens(candidate) > limit:
        return None
    return start


def _pack_segment(
    text: str,
    tokenizer: TokenizerProtocol,
    target_tokens: int,
    overlap_tokens: int,
) -> list[_PackedChunk]:
    units = _build_units(text, tokenizer, target_tokens)
    if not units:
        return []

    packed: list[_PackedChunk] = []
    unit_index = 0
    previous: _PackedChunk | None = None
    while unit_index < len(units):
        span_start: int | None = None
        if previous is not None and overlap_tokens > 0:
            next_unit_count = units[unit_index].token_count
            suffix_limit = min(overlap_tokens, target_tokens - next_unit_count)
            if suffix_limit > 0:
                suffix_offset = _suffix_start_offset(previous.content, suffix_limit, tokenizer)
                if suffix_offset is not None:
                    span_start = previous.char_start + suffix_offset

        start_index = unit_index
        if span_start is not None:
            current_end = span_start
            while unit_index < len(units):
                candidate_end = units[unit_index].char_end
                if tokenizer.count_tokens(text[span_start:candidate_end]) <= target_tokens:
                    current_end = candidate_end
                    unit_index += 1
                else:
                    break
            if unit_index == start_index:
                # Overlap prefix blocked the next unit; restart without overlap.
                span_start = units[unit_index].char_start
                current_end = units[unit_index].char_end
                unit_index += 1
                while unit_index < len(units):
                    candidate_end = units[unit_index].char_end
                    if tokenizer.count_tokens(text[span_start:candidate_end]) <= target_tokens:
                        current_end = candidate_end
                        unit_index += 1
                    else:
                        break
        else:
            span_start = units[unit_index].char_start
            current_end = units[unit_index].char_end
            unit_index += 1
            while unit_index < len(units):
                candidate_end = units[unit_index].char_end
                if tokenizer.count_tokens(text[span_start:candidate_end]) <= target_tokens:
                    current_end = candidate_end
                    unit_index += 1
                else:
                    break

        slice_text = text[span_start:current_end]
        content = slice_text.strip()
        if not content:
            continue
        leading = len(slice_text) - len(slice_text.lstrip())
        trailing = len(slice_text) - len(slice_text.rstrip())
        chunk = _PackedChunk(
            content=content,
            char_start=span_start + leading,
            char_end=current_end - trailing,
        )
        packed.append(chunk)
        previous = chunk
    return packed


def _is_paragraph_segment(segment: ParsedSegment) -> bool:
    if segment.page_number is not None:
        return False
    locator = segment.locator
    if locator.get("type") != "paragraphs":
        return False
    start = locator.get("start")
    end = locator.get("end")
    return (
        isinstance(start, int)
        and not isinstance(start, bool)
        and isinstance(end, int)
        and not isinstance(end, bool)
        and start > 0
        and end >= start
    )


def _iter_chunk_groups(parsed: ParsedDocument) -> Iterator[_ChunkGroup]:
    segments = parsed.segments
    index = 0
    while index < len(segments):
        segment = segments[index]
        if _is_paragraph_segment(segment):
            grouped: list[ParsedSegment] = []
            while index < len(segments) and _is_paragraph_segment(segments[index]):
                grouped.append(segments[index])
                index += 1
            text = ""
            spans: list[_ParagraphSpan] = []
            for item in grouped:
                if not item.text.strip():
                    continue
                if text:
                    text += "\n\n"
                char_start = len(text)
                text += item.text
                char_end = len(text)
                spans.append(
                    _ParagraphSpan(
                        char_start=char_start,
                        char_end=char_end,
                        para_start=int(item.locator["start"]),
                        para_end=int(item.locator["end"]),
                    )
                )
            if text.strip() and spans:
                yield _ChunkGroup(
                    text=text,
                    page_number=None,
                    locator=None,
                    paragraph_spans=tuple(spans),
                )
            continue
        yield _ChunkGroup(
            text=segment.text,
            page_number=segment.page_number,
            locator=dict(segment.locator),
            paragraph_spans=(),
        )
        index += 1


def _paragraph_locator_for_span(
    group: _ChunkGroup,
    char_start: int,
    char_end: int,
) -> dict[str, Any]:
    intersecting = [
        span
        for span in group.paragraph_spans
        if span.char_start < char_end and span.char_end > char_start
    ]
    if not intersecting:
        raise RuntimeError("chunk span did not intersect an observed paragraph")
    return {
        "type": "paragraphs",
        "start": min(span.para_start for span in intersecting),
        "end": max(span.para_end for span in intersecting),
    }


def _chunk_id(
    document_id: str,
    attempt_id: str,
    page_number: int | None,
    locator: dict[str, Any],
    ordinal: int,
) -> uuid.UUID:
    locator_key = json.dumps(locator, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    key = "|".join(
        [
            document_id,
            attempt_id,
            str(page_number) if page_number is not None else "no-page",
            locator_key,
            str(ordinal),
        ]
    )
    return uuid.uuid5(CHUNK_ID_NAMESPACE, key)


def chunk_document(
    parsed: ParsedDocument,
    *,
    document_id: uuid.UUID | str,
    attempt_id: uuid.UUID | str,
    tokenizer: TokenizerProtocol,
    target_tokens: int = 400,
    overlap_ratio: float = 0.15,
    embedding_max_tokens: int = 512,
) -> ChunkingResult:
    """Chunk a parsed document with observed page/paragraph boundaries preserved.

    PDF page segments are chunked independently so chunks never span pages.
    Consecutive DOCX/plain paragraph segments are grouped up to the token budget
    with a ranged `{"type":"paragraphs","start":n,"end":m}` locator for the
    observed paragraphs intersecting each chunk. Empty/blank segments are
    skipped. Chunk IDs derive deterministically from document id, attempt id,
    page number, locator, and global chunk ordinal.

    `embedding_text` truncation is a defensive safety net: validated Settings
    keep `chunk_target_tokens <= embedding_max_tokens`, but callers (and later
    oversized row paths) can still exceed the window.
    """
    overlap_tokens = _validate_parameters(target_tokens, overlap_ratio, embedding_max_tokens)
    normalized_document_id = _normalize_uuid(document_id, "document_id")
    normalized_attempt_id = _normalize_uuid(attempt_id, "attempt_id")

    chunks: list[TextChunk] = []
    truncated_chunk_count = 0
    ordinal = 0

    for group in _iter_chunk_groups(parsed):
        if not group.text.strip():
            continue
        for packed in _pack_segment(group.text, tokenizer, target_tokens, overlap_tokens):
            content = packed.content
            content_token_count = tokenizer.count_tokens(content)
            embedding_text = content
            embedding_text_truncated = False
            warnings: tuple[str, ...] = ()
            if content_token_count > embedding_max_tokens:
                embedding_text = tokenizer.truncate_to_tokens(content, embedding_max_tokens)
                if not embedding_text.strip():
                    raise ValueError("embedding_text truncation returned empty text")
                if tokenizer.count_tokens(embedding_text) > embedding_max_tokens:
                    raise ValueError("embedding_text truncation exceeded token ceiling")
                embedding_text_truncated = True
                warnings = (_TRUNCATION_WARNING,)
                truncated_chunk_count += 1

            if group.paragraph_spans:
                locator = _paragraph_locator_for_span(group, packed.char_start, packed.char_end)
            else:
                locator = dict(group.locator or {})

            chunks.append(
                TextChunk(
                    chunk_id=_chunk_id(
                        normalized_document_id,
                        normalized_attempt_id,
                        group.page_number,
                        locator,
                        ordinal,
                    ),
                    content=content,
                    embedding_text=embedding_text,
                    page_number=group.page_number,
                    locator=locator,
                    content_token_count=content_token_count,
                    embedding_text_truncated=embedding_text_truncated,
                    warnings=warnings,
                )
            )
            ordinal += 1

    return ChunkingResult(
        chunks=tuple(chunks),
        truncated_chunk_count=truncated_chunk_count,
    )
