"""Unit tests for token-aware prose chunking with deterministic IDs and truncation metadata."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from app.ingestion.chunking import (
    CHUNK_ID_NAMESPACE,
    ChunkingResult,
    TextChunk,
    chunk_document,
)
from app.ingestion.parsers import (
    DOCX_MEDIA_TYPE,
    PDF_MEDIA_TYPE,
    PLAIN_TEXT_MEDIA_TYPE,
    ParsedDocument,
    ParsedSegment,
    parse_docx,
    parse_plain_text,
)

ROOT_DIR = Path(__file__).resolve().parents[3]
FIXTURES_DIR = ROOT_DIR / "tests" / "fixtures" / "ingestion"


class FakeTokenizer:
    """Deterministic whitespace-word tokenizer for chunking unit tests."""

    def __init__(self) -> None:
        self.truncate_calls: list[tuple[str, int]] = []

    def count_tokens(self, text: str) -> int:
        return len(text.split())

    def truncate_to_tokens(self, text: str, max_tokens: int) -> str:
        self.truncate_calls.append((text, max_tokens))
        words = text.split()
        if len(words) <= max_tokens:
            return text
        return " ".join(words[:max_tokens])


class CountingTokenizer(FakeTokenizer):
    """Fake tokenizer counting calls to prove measurement is delegated."""

    def __init__(self) -> None:
        super().__init__()
        self.count_calls = 0

    def count_tokens(self, text: str) -> int:
        self.count_calls += 1
        return super().count_tokens(text)


def make_parsed(segments: list[ParsedSegment], media_type: str = PDF_MEDIA_TYPE) -> ParsedDocument:
    observed = tuple(segment.page_number for segment in segments if segment.page_number is not None)
    return ParsedDocument(
        media_type=media_type,
        segments=tuple(segments),
        observed_page_numbers=observed,
    )


def sentence_tokens(index: int, token_count: int = 10) -> str:
    assert token_count >= 2
    words = (
        [f"S{index}"] + [f"w{index}_{word}" for word in range(token_count - 2)] + [f"end{index}."]
    )
    return " ".join(words)


def repeated_words(count: int) -> str:
    return " ".join(f"word{index}" for index in range(count))


def normalized_words(text: str) -> str:
    return " ".join(text.split())


def overlap_word_count(previous: str, following: str) -> int:
    prev_words = previous.split()
    next_words = following.split()
    limit = min(len(prev_words), len(next_words))
    for size in range(limit, 0, -1):
        if prev_words[-size:] == next_words[:size]:
            return size
    return 0


def test_chunks_carry_page_locator_content_and_deterministic_ids() -> None:
    document_id = uuid.uuid4()
    attempt_id = uuid.uuid4()
    segment_one = ParsedSegment(
        text=sentence_tokens(1, 10) + " " + sentence_tokens(2, 10),
        page_number=1,
        locator={"type": "page", "page": 1},
    )
    segment_two = ParsedSegment(
        text=sentence_tokens(3, 10),
        page_number=2,
        locator={"type": "page", "page": 2},
    )
    parsed = make_parsed([segment_one, segment_two])
    tokenizer = FakeTokenizer()

    first = chunk_document(
        parsed,
        document_id=document_id,
        attempt_id=attempt_id,
        tokenizer=tokenizer,
        target_tokens=25,
        overlap_ratio=0.0,
    )
    second = chunk_document(
        parsed,
        document_id=document_id,
        attempt_id=attempt_id,
        tokenizer=tokenizer,
        target_tokens=25,
        overlap_ratio=0.0,
    )
    assert isinstance(first, ChunkingResult)
    assert [chunk.chunk_id for chunk in first.chunks] == [chunk.chunk_id for chunk in second.chunks]
    assert [chunk.content for chunk in first.chunks] == [chunk.content for chunk in second.chunks]
    assert len({chunk.chunk_id for chunk in first.chunks}) == len(first.chunks)
    assert all(chunk.chunk_id.version == 5 for chunk in first.chunks)
    assert all(isinstance(chunk, TextChunk) for chunk in first.chunks)

    page_one_chunks = [chunk for chunk in first.chunks if chunk.page_number == 1]
    page_two_chunks = [chunk for chunk in first.chunks if chunk.page_number == 2]
    assert page_one_chunks and page_two_chunks
    for chunk in page_one_chunks:
        assert chunk.locator == {"type": "page", "page": 1}
        assert "S3" not in chunk.content
    for chunk in page_two_chunks:
        assert chunk.locator == {"type": "page", "page": 2}
        assert "S1" not in chunk.content and "S2" not in chunk.content
        assert "S3" in chunk.content
    assert page_one_chunks[0].locator is not segment_one.locator

    different_attempt = chunk_document(
        parsed,
        document_id=document_id,
        attempt_id=uuid.uuid4(),
        tokenizer=tokenizer,
        target_tokens=25,
        overlap_ratio=0.0,
    )
    assert [chunk.chunk_id for chunk in first.chunks] != [
        chunk.chunk_id for chunk in different_attempt.chunks
    ]
    different_document = chunk_document(
        parsed,
        document_id=uuid.uuid4(),
        attempt_id=attempt_id,
        tokenizer=tokenizer,
        target_tokens=25,
        overlap_ratio=0.0,
    )
    assert [chunk.chunk_id for chunk in first.chunks] != [
        chunk.chunk_id for chunk in different_document.chunks
    ]
    assert str(first.chunks[0].chunk_id) == str(
        uuid.uuid5(
            CHUNK_ID_NAMESPACE,
            "|".join(
                [
                    str(document_id),
                    str(attempt_id),
                    "1",
                    json.dumps({"page": 1, "type": "page"}, sort_keys=True, separators=(",", ":")),
                    "0",
                ]
            ),
        )
    )


def test_chunking_never_spans_two_pdf_pages_with_overlap_enabled() -> None:
    page_one = ParsedSegment(
        text=" ".join(sentence_tokens(index, 10) for index in range(1, 5)),
        page_number=1,
        locator={"type": "page", "page": 1},
    )
    page_two = ParsedSegment(
        text=" ".join(sentence_tokens(index, 10) for index in range(5, 9)),
        page_number=2,
        locator={"type": "page", "page": 2},
    )
    parsed = make_parsed([page_one, page_two])
    tokenizer = FakeTokenizer()
    result = chunk_document(
        parsed,
        document_id=uuid.uuid4(),
        attempt_id=uuid.uuid4(),
        tokenizer=tokenizer,
        target_tokens=30,
        overlap_ratio=0.15,
    )
    assert len(result.chunks) >= 3
    page_numbers = [chunk.page_number for chunk in result.chunks]
    assert page_numbers == sorted(page_numbers)
    for chunk in result.chunks:
        assert chunk.content_token_count <= 30
        if chunk.page_number == 1:
            assert chunk.locator == {"type": "page", "page": 1}
            assert all(f"S{index}" not in chunk.content for index in range(5, 9))
        else:
            assert chunk.page_number == 2
            assert chunk.locator == {"type": "page", "page": 2}
            assert all(f"S{index}" not in chunk.content for index in range(1, 5))


def test_budget_and_overlap_measured_through_injected_tokenizer() -> None:
    text = " ".join(sentence_tokens(index, 10) for index in range(1, 13))
    parsed = make_parsed(
        [
            ParsedSegment(
                text=text,
                page_number=1,
                locator={"type": "page", "page": 1},
            )
        ]
    )
    tokenizer = CountingTokenizer()
    result = chunk_document(
        parsed,
        document_id=uuid.uuid4(),
        attempt_id=uuid.uuid4(),
        tokenizer=tokenizer,
        target_tokens=40,
        overlap_ratio=0.15,
    )
    assert len(result.chunks) >= 3
    assert tokenizer.count_calls > len(result.chunks)
    assert all(chunk.content_token_count <= 40 for chunk in result.chunks)
    assert all(tokenizer.count_tokens(chunk.content) <= 40 for chunk in result.chunks)
    assert all(
        chunk.content_token_count == tokenizer.count_tokens(chunk.content)
        for chunk in result.chunks
    )

    overlaps = [
        overlap_word_count(previous.content, following.content)
        for previous, following in zip(result.chunks, result.chunks[1:], strict=False)
    ]
    expected_overlap = round(40 * 0.15)
    assert expected_overlap == 6
    assert all(1 <= overlap <= expected_overlap for overlap in overlaps), overlaps
    assert max(overlaps) >= 3
    assert all(chunk.embedding_text_truncated is False for chunk in result.chunks)
    assert all(chunk.warnings == () for chunk in result.chunks)
    assert all(chunk.warning_count == 0 for chunk in result.chunks)
    assert result.truncated_chunk_count == 0
    assert result.warning_count == 0


def test_embedding_text_truncates_with_warning_flag_and_count() -> None:
    content = repeated_words(600)
    parsed = make_parsed(
        [
            ParsedSegment(
                text=content,
                page_number=1,
                locator={"type": "page", "page": 1},
            )
        ]
    )
    tokenizer = FakeTokenizer()
    result = chunk_document(
        parsed,
        document_id=uuid.uuid4(),
        attempt_id=uuid.uuid4(),
        tokenizer=tokenizer,
        target_tokens=600,
        overlap_ratio=0.0,
        embedding_max_tokens=512,
    )
    assert len(result.chunks) == 1
    chunk = result.chunks[0]
    assert chunk.content == content
    assert chunk.content_token_count == 600
    assert chunk.embedding_text != chunk.content
    assert tokenizer.count_tokens(chunk.embedding_text) == 512
    assert chunk.embedding_text_truncated is True
    assert chunk.warnings == ("embedding_text_truncated",)
    assert chunk.warning_count == 1
    assert result.truncated_chunk_count == 1
    assert result.warning_count == 1
    assert tokenizer.truncate_calls == [(content, 512)]


def test_short_content_not_truncated_for_embedding() -> None:
    text = sentence_tokens(1, 10)
    parsed = make_parsed(
        [
            ParsedSegment(
                text=text,
                page_number=None,
                locator={"type": "paragraphs", "start": 1, "end": 1},
            )
        ],
        media_type=DOCX_MEDIA_TYPE,
    )
    tokenizer = FakeTokenizer()
    result = chunk_document(
        parsed,
        document_id=uuid.uuid4(),
        attempt_id=uuid.uuid4(),
        tokenizer=tokenizer,
        target_tokens=40,
        overlap_ratio=0.15,
        embedding_max_tokens=512,
    )
    chunk = result.chunks[0]
    assert chunk.content == text
    assert chunk.embedding_text == text
    assert chunk.embedding_text_truncated is False
    assert tokenizer.truncate_calls == []
    assert chunk.page_number is None
    assert chunk.locator == {"type": "paragraphs", "start": 1, "end": 1}


def test_oversized_unit_is_split_without_losing_text_or_exceeding_ceiling() -> None:
    original = repeated_words(250)
    parsed = make_parsed(
        [
            ParsedSegment(
                text=original,
                page_number=1,
                locator={"type": "page", "page": 1},
            )
        ]
    )
    tokenizer = FakeTokenizer()
    result = chunk_document(
        parsed,
        document_id=uuid.uuid4(),
        attempt_id=uuid.uuid4(),
        tokenizer=tokenizer,
        target_tokens=50,
        overlap_ratio=0.0,
    )
    assert len(result.chunks) >= 5
    assert all(chunk.content_token_count <= 50 for chunk in result.chunks)
    assert all(tokenizer.count_tokens(chunk.content) <= 50 for chunk in result.chunks)
    assert all(chunk.locator == {"type": "page", "page": 1} for chunk in result.chunks)
    combined = normalized_words(" ".join(chunk.content for chunk in result.chunks))
    assert combined == normalized_words(original)
    assert all(chunk.content for chunk in result.chunks)


def test_overlap_zero_preserves_all_non_whitespace_content_once() -> None:
    original = " ".join(sentence_tokens(index, 10) for index in range(1, 9))
    parsed = make_parsed(
        [
            ParsedSegment(
                text=original,
                page_number=1,
                locator={"type": "page", "page": 1},
            )
        ]
    )
    result = chunk_document(
        parsed,
        document_id=uuid.uuid4(),
        attempt_id=uuid.uuid4(),
        tokenizer=FakeTokenizer(),
        target_tokens=25,
        overlap_ratio=0.0,
    )
    assert len(result.chunks) >= 3
    combined = normalized_words(" ".join(chunk.content for chunk in result.chunks))
    assert combined == normalized_words(original)
    assert all(
        overlap_word_count(previous.content, following.content) == 0
        for previous, following in zip(result.chunks, result.chunks[1:], strict=False)
    )


def test_empty_and_whitespace_segments_are_skipped() -> None:
    parsed = make_parsed(
        [
            ParsedSegment(text="", page_number=1, locator={"type": "page", "page": 1}),
            ParsedSegment(text="   \n\t ", page_number=2, locator={"type": "page", "page": 2}),
            ParsedSegment(
                text="Actual synthetic content with enough words.",
                page_number=3,
                locator={"type": "page", "page": 3},
            ),
            ParsedSegment(
                text="\n\n",
                page_number=None,
                locator={"type": "paragraphs", "start": 2, "end": 2},
            ),
        ]
    )
    tokenizer = FakeTokenizer()
    result = chunk_document(
        parsed,
        document_id=uuid.uuid4(),
        attempt_id=uuid.uuid4(),
        tokenizer=tokenizer,
        target_tokens=50,
        overlap_ratio=0.15,
    )
    assert len(result.chunks) == 1
    chunk = result.chunks[0]
    assert chunk.page_number == 3
    assert chunk.locator == {"type": "page", "page": 3}
    assert chunk.content == "Actual synthetic content with enough words."

    empty_result = chunk_document(
        make_parsed([ParsedSegment(text=" ", page_number=1, locator={"type": "page", "page": 1})]),
        document_id=uuid.uuid4(),
        attempt_id=uuid.uuid4(),
        tokenizer=tokenizer,
    )
    assert empty_result.chunks == ()
    assert empty_result.truncated_chunk_count == 0


def test_parser_segments_from_docx_and_plain_fixtures_keep_null_page_locators() -> None:
    document_id = uuid.uuid4()
    attempt_id = uuid.uuid4()
    docx_bytes = (FIXTURES_DIR / "docx_prose.docx").read_bytes()
    parsed_docx = parse_docx(docx_bytes)
    docx_result = chunk_document(
        parsed_docx,
        document_id=document_id,
        attempt_id=attempt_id,
        tokenizer=FakeTokenizer(),
        target_tokens=100,
        overlap_ratio=0.15,
    )
    assert len(docx_result.chunks) == 1
    docx_chunk = docx_result.chunks[0]
    assert docx_chunk.page_number is None
    assert docx_chunk.locator == {"type": "paragraphs", "start": 1, "end": 5}
    assert "DOCX-MARKER-TITLE" in docx_chunk.content
    assert "DOCX-MARKER-PARA-FOUR" in docx_chunk.content

    plain_bytes = (FIXTURES_DIR / "plain_text.txt").read_bytes()
    parsed_plain = parse_plain_text(plain_bytes)
    plain_result = chunk_document(
        parsed_plain,
        document_id=document_id,
        attempt_id=attempt_id,
        tokenizer=FakeTokenizer(),
        target_tokens=100,
        overlap_ratio=0.15,
    )
    assert len(plain_result.chunks) == 1
    plain_chunk = plain_result.chunks[0]
    assert plain_chunk.page_number is None
    assert plain_chunk.locator == {"type": "paragraphs", "start": 1, "end": 4}
    assert "PLAIN-MARKER ALPHA" in plain_chunk.content
    assert "PLAIN-MARKER GAMMA" in plain_chunk.content
    assert parsed_plain.media_type == PLAIN_TEXT_MEDIA_TYPE


def test_paragraph_segments_group_into_ranged_locator_chunks_with_overlap() -> None:
    segments = [
        ParsedSegment(
            text=sentence_tokens(index, 10),
            page_number=None,
            locator={"type": "paragraphs", "start": index, "end": index},
        )
        for index in range(1, 6)
    ]
    parsed = make_parsed(segments, media_type=DOCX_MEDIA_TYPE)
    document_id = uuid.uuid4()
    attempt_id = uuid.uuid4()
    tokenizer = FakeTokenizer()
    result = chunk_document(
        parsed,
        document_id=document_id,
        attempt_id=attempt_id,
        tokenizer=tokenizer,
        target_tokens=25,
        overlap_ratio=0.15,
    )
    assert len(result.chunks) >= 3
    assert all(chunk.page_number is None for chunk in result.chunks)
    assert all(chunk.content_token_count <= 25 for chunk in result.chunks)
    assert all(chunk.locator["type"] == "paragraphs" for chunk in result.chunks)
    assert all(1 <= chunk.locator["start"] <= chunk.locator["end"] <= 5 for chunk in result.chunks)
    assert result.chunks[0].locator["start"] == 1
    assert result.chunks[-1].locator["end"] == 5
    assert any(chunk.locator["start"] < chunk.locator["end"] for chunk in result.chunks)
    all_content = " ".join(chunk.content for chunk in result.chunks)
    for index in range(1, 6):
        assert f"S{index}" in all_content
    overlaps = [
        overlap_word_count(previous.content, following.content)
        for previous, following in zip(result.chunks, result.chunks[1:], strict=False)
    ]
    assert all(overlap > 0 for overlap in overlaps)

    rerun = chunk_document(
        parsed,
        document_id=document_id,
        attempt_id=attempt_id,
        tokenizer=tokenizer,
        target_tokens=25,
        overlap_ratio=0.15,
    )
    assert [chunk.chunk_id for chunk in result.chunks] == [chunk.chunk_id for chunk in rerun.chunks]
    assert [chunk.locator for chunk in result.chunks] == [chunk.locator for chunk in rerun.chunks]


def test_whitespace_ending_unit_with_overlap_does_not_break_locator_mapping() -> None:
    # Regression from re-review: content boundaries following whitespace-ending
    # units must map locators by character offsets, not substring search.
    parsed = make_parsed(
        [
            ParsedSegment(
                text="alpha beta \ngamma delta",
                page_number=None,
                locator={"type": "paragraphs", "start": 1, "end": 1},
            )
        ],
        media_type=PLAIN_TEXT_MEDIA_TYPE,
    )
    result = chunk_document(
        parsed,
        document_id=uuid.uuid4(),
        attempt_id=uuid.uuid4(),
        tokenizer=FakeTokenizer(),
        target_tokens=3,
        overlap_ratio=0.5,
    )
    assert len(result.chunks) == 2
    assert [chunk.content for chunk in result.chunks] == ["alpha beta", "beta \ngamma delta"]
    assert all(
        chunk.locator == {"type": "paragraphs", "start": 1, "end": 1} for chunk in result.chunks
    )
    assert all(chunk.content_token_count <= 3 for chunk in result.chunks)
    assert overlap_word_count(result.chunks[0].content, result.chunks[1].content) == 1


def test_paragraph_run_interrupted_by_pdf_page_is_not_merged() -> None:
    parsed = make_parsed(
        [
            ParsedSegment(
                text=sentence_tokens(1, 10),
                page_number=None,
                locator={"type": "paragraphs", "start": 1, "end": 1},
            ),
            ParsedSegment(
                text=sentence_tokens(2, 10),
                page_number=4,
                locator={"type": "page", "page": 4},
            ),
            ParsedSegment(
                text=sentence_tokens(3, 10),
                page_number=None,
                locator={"type": "paragraphs", "start": 2, "end": 2},
            ),
        ]
    )
    result = chunk_document(
        parsed,
        document_id=uuid.uuid4(),
        attempt_id=uuid.uuid4(),
        tokenizer=FakeTokenizer(),
        target_tokens=100,
        overlap_ratio=0.15,
    )
    assert len(result.chunks) == 3
    assert [chunk.page_number for chunk in result.chunks] == [None, 4, None]
    assert [chunk.locator for chunk in result.chunks] == [
        {"type": "paragraphs", "start": 1, "end": 1},
        {"type": "page", "page": 4},
        {"type": "paragraphs", "start": 2, "end": 2},
    ]
    assert "S1" in result.chunks[0].content
    assert "S2" in result.chunks[1].content
    assert "S3" in result.chunks[2].content
    assert "S1" not in result.chunks[1].content
    assert "S2" not in result.chunks[2].content


def test_grouped_paragraphs_with_zero_overlap_preserve_all_content() -> None:
    original_segments = [
        ParsedSegment(
            text=sentence_tokens(index, 10),
            page_number=None,
            locator={"type": "paragraphs", "start": index, "end": index},
        )
        for index in range(1, 5)
    ]
    parsed = make_parsed(original_segments, media_type=DOCX_MEDIA_TYPE)
    result = chunk_document(
        parsed,
        document_id=uuid.uuid4(),
        attempt_id=uuid.uuid4(),
        tokenizer=FakeTokenizer(),
        target_tokens=25,
        overlap_ratio=0.0,
    )
    assert len(result.chunks) >= 2
    assert all(chunk.content_token_count <= 25 for chunk in result.chunks)
    assert all(chunk.page_number is None for chunk in result.chunks)
    assert all(chunk.locator["type"] == "paragraphs" for chunk in result.chunks)
    source_words = normalized_words(" ".join(segment.text for segment in original_segments))
    chunk_words = normalized_words(" ".join(chunk.content for chunk in result.chunks))
    assert chunk_words == source_words
    assert result.chunks[0].locator["start"] == 1
    assert result.chunks[-1].locator["end"] == 4


def test_long_prose_fixture_chunks_within_budget_deterministically() -> None:
    parsed = parse_plain_text((FIXTURES_DIR / "long_prose.txt").read_bytes())
    document_id = uuid.uuid4()
    attempt_id = uuid.uuid4()
    tokenizer = FakeTokenizer()
    first = chunk_document(
        parsed,
        document_id=document_id,
        attempt_id=attempt_id,
        tokenizer=tokenizer,
        target_tokens=40,
        overlap_ratio=0.15,
    )
    second = chunk_document(
        parsed,
        document_id=document_id,
        attempt_id=attempt_id,
        tokenizer=tokenizer,
        target_tokens=40,
        overlap_ratio=0.15,
    )
    assert len(first.chunks) > 1
    assert all(chunk.content_token_count <= 40 for chunk in first.chunks)
    assert [chunk.chunk_id for chunk in first.chunks] == [chunk.chunk_id for chunk in second.chunks]
    assert [chunk.content for chunk in first.chunks] == [chunk.content for chunk in second.chunks]
    assert all(chunk.page_number is None for chunk in first.chunks)
    assert all(
        chunk.locator == {"type": "paragraphs", "start": 1, "end": 1} for chunk in first.chunks
    )


def test_parameter_validation() -> None:
    parsed = make_parsed(
        [
            ParsedSegment(
                text="Enough synthetic content here.",
                page_number=1,
                locator={"type": "page", "page": 1},
            )
        ]
    )
    kwargs: dict[str, Any] = {
        "document_id": uuid.uuid4(),
        "attempt_id": uuid.uuid4(),
        "tokenizer": FakeTokenizer(),
    }
    for target, ratio, embed_max in [
        (0, 0.15, 512),
        (-10, 0.15, 512),
        (40, -0.1, 512),
        (40, 1.0, 512),
        (40, 1.5, 512),
        (40, float("nan"), 512),
        (40, float("inf"), 512),
        (40, 0.15, 0),
        (1, 0.99, 512),
    ]:
        with pytest.raises(ValueError):
            chunk_document(
                parsed,
                **kwargs,
                target_tokens=target,
                overlap_ratio=ratio,
                embedding_max_tokens=embed_max,
            )
    with pytest.raises(ValueError):
        chunk_document(
            parsed,
            document_id="not-a-uuid",
            attempt_id=uuid.uuid4(),
            tokenizer=FakeTokenizer(),
        )
    with pytest.raises(ValueError):
        chunk_document(
            parsed,
            document_id=uuid.uuid4(),
            attempt_id="not-a-uuid",
            tokenizer=FakeTokenizer(),
        )


def test_truncation_rejects_invalid_adapter_output() -> None:
    parsed = make_parsed(
        [
            ParsedSegment(
                text=repeated_words(20),
                page_number=None,
                locator={"type": "paragraphs", "start": 1, "end": 1},
            )
        ]
    )

    class EmptyTruncator(FakeTokenizer):
        def truncate_to_tokens(self, text: str, max_tokens: int) -> str:
            return "   "

    with pytest.raises(ValueError, match="empty"):
        chunk_document(
            parsed,
            document_id=uuid.uuid4(),
            attempt_id=uuid.uuid4(),
            tokenizer=EmptyTruncator(),
            target_tokens=20,
            overlap_ratio=0.0,
            embedding_max_tokens=5,
        )

    class OverLimitTruncator(FakeTokenizer):
        def truncate_to_tokens(self, text: str, max_tokens: int) -> str:
            return text

    with pytest.raises(ValueError, match="exceeded"):
        chunk_document(
            parsed,
            document_id=uuid.uuid4(),
            attempt_id=uuid.uuid4(),
            tokenizer=OverLimitTruncator(),
            target_tokens=20,
            overlap_ratio=0.0,
            embedding_max_tokens=5,
        )
