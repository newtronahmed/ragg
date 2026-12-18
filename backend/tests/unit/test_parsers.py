"""Unit tests for pure PDF/DOCX/plain-text parsers and observed locators."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import docx
import pymupdf
import pytest

from app.ingestion.parsers import (
    DOCX_MEDIA_TYPE,
    PDF_MEDIA_TYPE,
    PLAIN_TEXT_MEDIA_TYPE,
    CorruptDocumentError,
    NoExtractableTextError,
    ParsedDocument,
    ParsedSegment,
    UnsupportedFileTypeError,
    parse_document,
    parse_docx,
    parse_pdf,
    parse_plain_text,
)

ROOT_DIR = Path(__file__).resolve().parents[3]
FIXTURES_DIR = ROOT_DIR / "tests" / "fixtures" / "ingestion"


def ground_truth() -> dict[str, dict[str, Any]]:
    payload = json.loads((FIXTURES_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    return {entry["name"]: entry for entry in payload["fixtures"]}


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES_DIR / name).read_bytes()


def make_pdf(text: str) -> bytes:
    document = pymupdf.open()
    page = document.new_page(width=612, height=792)
    page.insert_text((72, 72), text, fontsize=11, fontname="helv")
    data = document.tobytes(garbage=3, deflate=True)
    document.close()
    return data


def make_multi_page_pdf(page_texts: list[str]) -> bytes:
    document = pymupdf.open()
    for text in page_texts:
        page = document.new_page(width=612, height=792)
        if text:
            page.insert_text((72, 72), text, fontsize=11, fontname="helv")
    data = document.tobytes(garbage=3, deflate=True)
    document.close()
    return data


def make_encrypted_pdf() -> bytes:
    document = pymupdf.open()
    page = document.new_page(width=612, height=792)
    page.insert_text((72, 72), "encrypted synthetic marker", fontsize=11, fontname="helv")
    data = document.tobytes(
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        owner_pw="owner-password",
        user_pw="user-password",
    )
    return data


def make_docx(paragraphs: list[str]) -> bytes:
    document = docx.Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def assert_segments_observed(parsed: ParsedDocument, expected_page_numbers: list[int]) -> None:
    assert [
        segment.page_number for segment in parsed.segments if segment.page_number is not None
    ] == (expected_page_numbers)
    assert list(parsed.observed_page_numbers) == expected_page_numbers
    for segment in parsed.segments:
        assert isinstance(segment, ParsedSegment)
        assert segment.locator["type"]
        if segment.page_number is not None:
            assert segment.locator == {"type": "page", "page": segment.page_number}


def test_pdf_single_page_fixture_observed_page_and_markers() -> None:
    entry = ground_truth()["text_single_page.pdf"]
    parsed = parse_document(fixture_bytes("text_single_page.pdf"), PDF_MEDIA_TYPE)
    assert parsed.media_type == PDF_MEDIA_TYPE
    assert len(parsed.segments) == 1
    segment = parsed.segments[0]
    assert segment.page_number == 1
    assert segment.locator == {"type": "page", "page": 1}
    assert entry["expected_page_numbers"] == [1]
    assert_segments_observed(parsed, [1])
    for marker in entry["expected_markers"]:
        assert marker in segment.text


def test_pdf_multi_page_fixture_keeps_pages_isolated() -> None:
    entry = ground_truth()["text_multi_page.pdf"]
    parsed = parse_pdf(
        fixture_bytes("text_multi_page.pdf"),
        min_extractable_text_chars=20,
    )
    assert parsed.media_type == PDF_MEDIA_TYPE
    assert [segment.page_number for segment in parsed.segments] == [1, 2, 3]
    assert list(parsed.observed_page_numbers) == [1, 2, 3]
    for expected_page in entry["expected_pages"]:
        page_number = expected_page["page_number"]
        segment = next(item for item in parsed.segments if item.page_number == page_number)
        assert segment.locator == {"type": "page", "page": page_number}
        for marker in expected_page["markers"]:
            assert marker in segment.text
        for other_page in entry["expected_pages"]:
            if other_page["page_number"] == page_number:
                continue
            for other_marker in other_page["markers"]:
                if other_marker.startswith("PDF-PAGE-"):
                    assert other_marker not in segment.text


def test_pdf_table_multicolumn_fixture_best_effort_observed_page() -> None:
    entry = ground_truth()["table_multicolumn.pdf"]
    parsed = parse_pdf(fixture_bytes("table_multicolumn.pdf"), min_extractable_text_chars=20)
    assert len(parsed.segments) == 1
    segment = parsed.segments[0]
    assert segment.page_number == 1
    assert_segments_observed(parsed, [1])
    for marker in entry["expected_markers"]:
        assert marker in segment.text


def test_pdf_skips_blank_pages_without_fabricating_page_numbers() -> None:
    data = make_multi_page_pdf(
        ["PAGE-ONE-MARKER text present here", "", "PAGE-THREE-MARKER present"]
    )
    parsed = parse_pdf(data, min_extractable_text_chars=10)
    assert [segment.page_number for segment in parsed.segments] == [1, 3]
    assert list(parsed.observed_page_numbers) == [1, 3]
    assert parsed.segments[0].locator == {"type": "page", "page": 1}
    assert parsed.segments[1].locator == {"type": "page", "page": 3}
    assert "PAGE-ONE-MARKER" in parsed.segments[0].text
    assert "PAGE-THREE-MARKER" in parsed.segments[1].text


def test_pdf_image_only_fixture_raises_no_extractable_text() -> None:
    with pytest.raises(NoExtractableTextError, match="no extractable text"):
        parse_pdf(fixture_bytes("image_only.pdf"))


def test_pdf_corrupt_fixture_raises_corrupt_document_error() -> None:
    with pytest.raises(CorruptDocumentError):
        parse_pdf(fixture_bytes("corrupt.pdf"))
    with pytest.raises(CorruptDocumentError):
        parse_pdf(b"")
    with pytest.raises(CorruptDocumentError):
        parse_pdf(b"not a pdf at all" * 10)


def test_encrypted_pdf_raises_corrupt_document_error_not_no_text() -> None:
    encrypted = make_encrypted_pdf()
    with pytest.raises(CorruptDocumentError) as error:
        parse_pdf(encrypted)
    assert "encrypted" in str(error.value)
    assert "user-password" not in str(error.value)
    assert "encrypted synthetic marker" not in str(error.value)


def test_plain_text_fixture_paragraphs_and_locators() -> None:
    entry = ground_truth()["plain_text.txt"]
    parsed = parse_document(fixture_bytes("plain_text.txt"), PLAIN_TEXT_MEDIA_TYPE)
    assert parsed.media_type == PLAIN_TEXT_MEDIA_TYPE
    assert parsed.observed_page_numbers == ()
    assert len(parsed.segments) == len(entry["expected_paragraphs"]) == 4
    for index, (segment, expected) in enumerate(
        zip(parsed.segments, entry["expected_paragraphs"], strict=True), start=1
    ):
        assert segment.page_number is None
        assert segment.locator == {"type": "paragraphs", "start": index, "end": index}
        assert segment.text == expected["text"]
    full_text = "\n".join(segment.text for segment in parsed.segments)
    for marker in entry["expected_markers"]:
        assert marker in full_text


def test_plain_text_normalizes_newlines_and_bom() -> None:
    data = b"\xef\xbb\xbfFirst paragraph here.\r\n\r\nSecond paragraph here.\r\n"
    parsed = parse_plain_text(data, min_extractable_text_chars=5)
    assert [segment.text for segment in parsed.segments] == [
        "First paragraph here.",
        "Second paragraph here.",
    ]
    assert [segment.locator for segment in parsed.segments] == [
        {"type": "paragraphs", "start": 1, "end": 1},
        {"type": "paragraphs", "start": 2, "end": 2},
    ]


def test_plain_text_blank_only_and_invalid_utf8_fail_typed() -> None:
    for blank in (b"", b"   \n\n \t\n", b"\n\n\n"):
        with pytest.raises(NoExtractableTextError, match="no extractable text"):
            parse_plain_text(blank)
    with pytest.raises(CorruptDocumentError):
        parse_plain_text(b"\xff\xfe\x00invalid utf8")


def test_long_prose_fixture_parses_as_single_paragraph() -> None:
    entry = ground_truth()["long_prose.txt"]
    parsed = parse_plain_text(fixture_bytes("long_prose.txt"), min_extractable_text_chars=20)
    assert len(parsed.segments) == 1
    segment = parsed.segments[0]
    assert segment.page_number is None
    assert segment.locator == {"type": "paragraphs", "start": 1, "end": 1}
    assert len(segment.text) >= entry["expected_min_chars"]
    for marker in entry["expected_markers"]:
        assert marker in segment.text


def test_docx_fixture_paragraphs_and_locators() -> None:
    entry = ground_truth()["docx_prose.docx"]
    parsed = parse_document(fixture_bytes("docx_prose.docx"), DOCX_MEDIA_TYPE)
    assert parsed.media_type == DOCX_MEDIA_TYPE
    assert parsed.observed_page_numbers == ()
    assert len(parsed.segments) == len(entry["expected_paragraphs"]) == 5
    for index, (segment, expected) in enumerate(
        zip(parsed.segments, entry["expected_paragraphs"], strict=True), start=1
    ):
        assert segment.page_number is None
        assert segment.locator == {"type": "paragraphs", "start": index, "end": index}
        assert segment.text == expected["text"]
    full_text = "\n".join(segment.text for segment in parsed.segments)
    for marker in entry["expected_markers"]:
        assert marker in full_text


def test_docx_blank_paragraphs_skipped_but_indices_preserved() -> None:
    data = make_docx(["First synthetic paragraph.", "   ", "Third synthetic paragraph."])
    parsed = parse_docx(data, min_extractable_text_chars=10)
    assert [segment.text for segment in parsed.segments] == [
        "First synthetic paragraph.",
        "Third synthetic paragraph.",
    ]
    assert [segment.locator for segment in parsed.segments] == [
        {"type": "paragraphs", "start": 1, "end": 1},
        {"type": "paragraphs", "start": 3, "end": 3},
    ]
    assert all(segment.page_number is None for segment in parsed.segments)


def test_docx_blank_only_and_corrupt_fail_typed() -> None:
    with pytest.raises(NoExtractableTextError, match="no extractable text"):
        parse_docx(make_docx([]), min_extractable_text_chars=1)
    with pytest.raises(NoExtractableTextError, match="no extractable text"):
        parse_docx(make_docx(["   ", ""]), min_extractable_text_chars=1)
    for corrupt in (b"", b"not a docx file", b"PK\x03\x04" + b"\x00" * 40):
        with pytest.raises(CorruptDocumentError):
            parse_docx(corrupt)


def test_unsupported_media_type_raises_typed_error() -> None:
    with pytest.raises(UnsupportedFileTypeError):
        parse_document(b"some bytes", "image/png")
    with pytest.raises(UnsupportedFileTypeError):
        parse_document(b"some bytes", "application/msword")
    with pytest.raises(UnsupportedFileTypeError):
        parse_document(b"some bytes", "   ")


def test_media_type_dispatch_normalizes_case_and_parameters() -> None:
    data = b"Plain text content with enough characters."
    parsed = parse_document(data, "Text/Plain; charset=utf-8")
    assert parsed.media_type == PLAIN_TEXT_MEDIA_TYPE
    assert len(parsed.segments) == 1
    assert parsed.segments[0].text == data.decode("utf-8")


def test_min_extractable_text_chars_threshold_boundary_pdf() -> None:
    below = make_pdf("A" * 19)
    at_minimum = make_pdf("B" * 20)
    with pytest.raises(NoExtractableTextError, match="no extractable text"):
        parse_pdf(below, min_extractable_text_chars=20)
    parsed = parse_pdf(at_minimum, min_extractable_text_chars=20)
    assert len(parsed.segments) == 1
    assert parsed.segments[0].text == "B" * 20


def test_min_extractable_text_chars_threshold_boundary_plain() -> None:
    with pytest.raises(NoExtractableTextError, match="no extractable text"):
        parse_plain_text(b"C" * 19, min_extractable_text_chars=20)
    parsed = parse_plain_text(b"D" * 20, min_extractable_text_chars=20)
    assert parsed.segments[0].text == "D" * 20


def test_nonpositive_min_extractable_chars_rejected() -> None:
    for value in (0, -1):
        with pytest.raises(ValueError):
            parse_pdf(make_pdf("Enough text for parsing."), min_extractable_text_chars=value)
        with pytest.raises(ValueError):
            parse_docx(make_docx(["Enough text for parsing."]), min_extractable_text_chars=value)
        with pytest.raises(ValueError):
            parse_plain_text(b"Enough text for parsing.", min_extractable_text_chars=value)


def test_parser_errors_do_not_echo_document_content() -> None:
    secret_marker = "SENSITIVE-CONTENT-MARKER-12345"
    corrupt_pdf = b"%PDF-1.7\n" + secret_marker.encode("utf-8")
    with pytest.raises(CorruptDocumentError) as pdf_error:
        parse_pdf(corrupt_pdf)
    assert secret_marker not in str(pdf_error.value)
    with pytest.raises(CorruptDocumentError) as docx_error:
        parse_docx(secret_marker.encode("utf-8"))
    assert secret_marker not in str(docx_error.value)
    with pytest.raises(NoExtractableTextError) as image_error:
        parse_pdf(fixture_bytes("image_only.pdf"))
    assert "no extractable text" in str(image_error.value)
