"""Pure prose parsers for PDF, DOCX, and plain-text documents.

Parsers operate only on in-memory bytes and return parser-observed segments with
locators. They never fabricate page numbers, touch the database/network, or
include document content in error messages.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from typing import Any

import docx
import pymupdf

PDF_MEDIA_TYPE = "application/pdf"
DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PLAIN_TEXT_MEDIA_TYPE = "text/plain"
SUPPORTED_MEDIA_TYPES = frozenset({PDF_MEDIA_TYPE, DOCX_MEDIA_TYPE, PLAIN_TEXT_MEDIA_TYPE})

_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n+")


class ParsingError(Exception):
    """Base class for typed, safe parser failures."""


class NoExtractableTextError(ParsingError):
    """Document has no usable text (for example scanned/image-only)."""


class CorruptDocumentError(ParsingError):
    """Document bytes are corrupt or unreadable for the declared media type."""


class UnsupportedFileTypeError(ParsingError):
    """Media type is not one of the supported prose formats."""


@dataclass(frozen=True)
class ParsedSegment:
    """One observed parser segment with its locator and optional real page number."""

    text: str
    page_number: int | None
    locator: dict[str, Any]


@dataclass(frozen=True)
class ParsedDocument:
    """Result of parsing a document into observed segments."""

    media_type: str
    segments: tuple[ParsedSegment, ...]
    observed_page_numbers: tuple[int, ...]


def _normalize_media_type(media_type: str) -> str:
    return media_type.split(";", 1)[0].strip().lower()


def _non_whitespace_length(text: str) -> int:
    return sum(1 for char in text if not char.isspace())


def _validate_min_chars(min_extractable_text_chars: int) -> None:
    if min_extractable_text_chars <= 0:
        raise ValueError("min_extractable_text_chars must be greater than zero")


def _ensure_extractable_text(
    segments: list[ParsedSegment], min_extractable_text_chars: int
) -> tuple[ParsedSegment, ...]:
    total = sum(_non_whitespace_length(segment.text) for segment in segments)
    if total < min_extractable_text_chars:
        raise NoExtractableTextError("no extractable text")
    return tuple(segments)


def parse_pdf(data: bytes, *, min_extractable_text_chars: int = 20) -> ParsedDocument:
    """Parse PDF bytes page by page using PyMuPDF.

    Only pages with non-whitespace text produce segments; their 1-based
    page_number is the observed PDF page index. Total non-whitespace text below
    the minimum raises NoExtractableTextError. An openable PDF with no text
    pages (for example repairable/lenient parse or scanned pages) is classified
    as no-extractable-text, not corrupt; hard open/page failures are corrupt.
    """
    _validate_min_chars(min_extractable_text_chars)
    if not data:
        raise CorruptDocumentError("PDF is corrupt or unreadable")
    try:
        document = pymupdf.open(stream=data, filetype="pdf")
    except Exception:
        raise CorruptDocumentError("PDF is corrupt or unreadable") from None

    segments: list[ParsedSegment] = []
    observed_pages: list[int] = []
    try:
        if bool(getattr(document, "needs_pass", False)):
            raise CorruptDocumentError("PDF is encrypted or unreadable")
        for page_index in range(document.page_count):
            try:
                page = document.load_page(page_index)
                text = page.get_text("text").strip()
            except Exception:
                raise CorruptDocumentError("PDF is corrupt or unreadable") from None
            if not text:
                continue
            page_number = int(page.number) + 1
            observed_pages.append(page_number)
            segments.append(
                ParsedSegment(
                    text=text,
                    page_number=page_number,
                    locator={"type": "page", "page": page_number},
                )
            )
    finally:
        document.close()

    return ParsedDocument(
        media_type=PDF_MEDIA_TYPE,
        segments=_ensure_extractable_text(segments, min_extractable_text_chars),
        observed_page_numbers=tuple(observed_pages),
    )


def parse_docx(data: bytes, *, min_extractable_text_chars: int = 20) -> ParsedDocument:
    """Parse DOCX bytes into observed paragraphs with 1-based paragraph locators.

    Page numbers are always null because DOCX paragraphs have no observed page;
    locators carry the 1-based paragraph range for each non-empty paragraph.
    DOCX table content is intentionally not extracted in this slice.
    """
    _validate_min_chars(min_extractable_text_chars)
    if not data:
        raise CorruptDocumentError("DOCX is corrupt or unreadable")
    try:
        document = docx.Document(io.BytesIO(data))
        raw_paragraphs = [paragraph.text for paragraph in document.paragraphs]
    except Exception:
        raise CorruptDocumentError("DOCX is corrupt or unreadable") from None

    segments: list[ParsedSegment] = []
    for index, paragraph in enumerate(raw_paragraphs, start=1):
        text = paragraph.strip()
        if not text:
            continue
        segments.append(
            ParsedSegment(
                text=text,
                page_number=None,
                locator={"type": "paragraphs", "start": index, "end": index},
            )
        )

    return ParsedDocument(
        media_type=DOCX_MEDIA_TYPE,
        segments=_ensure_extractable_text(segments, min_extractable_text_chars),
        observed_page_numbers=(),
    )


def parse_plain_text(data: bytes, *, min_extractable_text_chars: int = 20) -> ParsedDocument:
    """Parse UTF-8 plain-text bytes into paragraphs separated by blank lines."""
    _validate_min_chars(min_extractable_text_chars)
    try:
        decoded = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise CorruptDocumentError("plain text is not valid UTF-8") from None
    normalized = decoded.replace("\r\n", "\n").replace("\r", "\n")
    paragraphs = [
        paragraph.strip() for paragraph in _PARAGRAPH_BREAK.split(normalized) if paragraph.strip()
    ]
    segments = [
        ParsedSegment(
            text=paragraph,
            page_number=None,
            locator={"type": "paragraphs", "start": index, "end": index},
        )
        for index, paragraph in enumerate(paragraphs, start=1)
    ]
    return ParsedDocument(
        media_type=PLAIN_TEXT_MEDIA_TYPE,
        segments=_ensure_extractable_text(segments, min_extractable_text_chars),
        observed_page_numbers=(),
    )


def parse_document(
    data: bytes,
    media_type: str,
    *,
    min_extractable_text_chars: int = 20,
) -> ParsedDocument:
    """Dispatch to a pure parser for a supported media type."""
    normalized = _normalize_media_type(media_type)
    if normalized == PDF_MEDIA_TYPE:
        return parse_pdf(data, min_extractable_text_chars=min_extractable_text_chars)
    if normalized == DOCX_MEDIA_TYPE:
        return parse_docx(data, min_extractable_text_chars=min_extractable_text_chars)
    if normalized == PLAIN_TEXT_MEDIA_TYPE:
        return parse_plain_text(data, min_extractable_text_chars=min_extractable_text_chars)
    raise UnsupportedFileTypeError("unsupported media type")
