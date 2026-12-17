#!/usr/bin/env python3
"""Generate and validate deterministic synthetic ingestion fixtures.

Usage (from repo root):
    uv --directory backend run python ../scripts/generate-ingestion-fixtures.py
    uv --directory backend run python ../scripts/generate-ingestion-fixtures.py --check

Writes fixtures under tests/fixtures/ingestion/ plus ground_truth.json. All
content is synthetic test-only text; no production or copyrighted material.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import io
import json
import struct
import sys
import zipfile
import zlib
from pathlib import Path
from typing import Any

import docx
import pymupdf

ROOT_DIR = Path(__file__).resolve().parents[1]
FIXTURES_DIR = ROOT_DIR / "tests" / "fixtures" / "ingestion"
GROUND_TRUTH_PATH = FIXTURES_DIR / "ground_truth.json"

PLAIN_PARAGRAPHS = [
    "PLAIN-MARKER ALPHA introduces the synthetic plain-text fixture.",
    "Summary paragraph one mentions ACME-PLAIN-001 and the value of 42 units.",
    "Second paragraph includes PLAIN-MARKER BETA and reference SKU-PLAIN-7.",
    "Final paragraph closes with PLAIN-MARKER GAMMA.",
]
PLAIN_MARKERS = [
    "PLAIN-MARKER ALPHA",
    "PLAIN-MARKER BETA",
    "PLAIN-MARKER GAMMA",
    "ACME-PLAIN-001",
    "SKU-PLAIN-7",
]

LONG_SENTENCE = (
    "This synthetic clause describes procurement obligations, delivery windows, "
    "and invoice references for contract records. "
)
LONG_PROSE_TEXT = "LONG-MARKER-START " + (LONG_SENTENCE * 70).strip() + " LONG-MARKER-END.\n"

DOCX_PARAGRAPHS = [
    "DOCX-MARKER-TITLE synthetic fixture document.",
    "DOCX-MARKER-PARA-ONE describes an agreement with Acme Synthetic Corp.",
    "DOCX-MARKER-PARA-TWO states delivery on March 14, 2026.",
    "DOCX-MARKER-PARA-THREE references SKU-DOCX-42.",
    "DOCX-MARKER-PARA-FOUR closes the synthetic fixture.",
]
DOCX_MARKERS = [
    "DOCX-MARKER-TITLE",
    "DOCX-MARKER-PARA-ONE",
    "DOCX-MARKER-PARA-TWO",
    "DOCX-MARKER-PARA-THREE",
    "DOCX-MARKER-PARA-FOUR",
    "SKU-DOCX-42",
]

PDF_SINGLE_PAGES = [
    [
        "PDF-SINGLE-MARKER synthetic single-page document.",
        "Contract PRD-1001 covers synthetic procurement terms.",
        "Prepared for fixture validation only.",
    ]
]
PDF_SINGLE_MARKERS = ["PDF-SINGLE-MARKER", "PRD-1001", "synthetic single-page document"]

PDF_MULTI_PAGES = [
    [
        "PDF-PAGE-ONE-MARKER synthetic page one.",
        "Agreement between Acme Synthetic Corp and Beta Fixture Ltd.",
    ],
    [
        "PDF-PAGE-TWO-MARKER synthetic page two.",
        "Delivery is scheduled for March 14, 2026.",
    ],
    [
        "PDF-PAGE-THREE-MARKER synthetic page three.",
        "Reference code SKU-PDF-303 closes the fixture.",
    ],
]
PDF_MULTI_MARKERS_BY_PAGE = {
    1: ["PDF-PAGE-ONE-MARKER", "Acme Synthetic Corp", "Beta Fixture Ltd"],
    2: ["PDF-PAGE-TWO-MARKER", "March 14, 2026"],
    3: ["PDF-PAGE-THREE-MARKER", "SKU-PDF-303"],
}

TABLE_MARKERS = [
    "TABLE-MULTICOLUMN-MARKER",
    "TABLE-LEFT-COL1",
    "TABLE-RIGHT-COL2",
    "ROW-A-LEFT",
    "ROW-A-RIGHT",
    "ROW-B-LEFT",
    "ROW-B-RIGHT",
]

CORRUPT_PDF_BYTES = b"%PDF-1.7\n% synthetic corrupt fixture: truncated header, no objects\n"


class FixtureValidationError(Exception):
    """Raised when committed fixtures do not match ground truth."""


def _tiny_png() -> bytes:
    """Return a deterministic 16x16 solid-color PNG for the image-only fixture."""
    width = height = 16
    row = b"\x00" + bytes([120, 80, 200]) * width
    raw = row * height

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _set_pdf_metadata(document: Any, title: str) -> None:
    document.set_metadata(
        {
            "title": title,
            "author": "ragg test fixtures",
            "creator": "scripts/generate-ingestion-fixtures.py",
            "producer": "ragg synthetic fixtures",
            "creationDate": "D:20260101000000Z",
            "modDate": "D:20260101000000Z",
        }
    )


def _pdf_bytes(document: Any) -> bytes:
    data = document.tobytes(
        garbage=3,
        deflate=True,
        no_new_id=1,
        reproducible=True,
    )
    document.close()
    return data


def _render_pdf(pages: list[list[str]]) -> bytes:
    document = pymupdf.open()
    _set_pdf_metadata(document, "Synthetic text PDF fixture")
    for lines in pages:
        page = document.new_page(width=612, height=792)
        y = 72
        for line in lines:
            page.insert_text((72, y), line, fontsize=11, fontname="helv")
            y += 18
    return _pdf_bytes(document)


def _render_table_pdf() -> bytes:
    document = pymupdf.open()
    _set_pdf_metadata(document, "Synthetic table/multicolumn PDF fixture")
    page = document.new_page(width=612, height=792)
    page.insert_text(
        (72, 72),
        "TABLE-MULTICOLUMN-MARKER synthetic table fixture",
        fontsize=11,
        fontname="helv",
    )
    page.insert_text((72, 110), "TABLE-LEFT-COL1 left column header", fontsize=10, fontname="helv")
    page.insert_text((330, 110), "TABLE-RIGHT-COL2 right column header", fontsize=10, fontname="helv")
    rows = [
        ("ROW-A-LEFT invoice 100", "ROW-A-RIGHT amount 450"),
        ("ROW-B-LEFT invoice 200", "ROW-B-RIGHT amount 900"),
    ]
    y = 140
    for left, right in rows:
        page.insert_text((72, y), left, fontsize=10, fontname="helv")
        page.insert_text((330, y), right, fontsize=10, fontname="helv")
        y += 24
    for x in (64, 320, 520):
        page.draw_line((x, 96), (x, y))
    return _pdf_bytes(document)


def _render_image_only_pdf() -> bytes:
    document = pymupdf.open()
    _set_pdf_metadata(document, "Synthetic image-only PDF fixture")
    page = document.new_page(width=612, height=792)
    page.insert_image(pymupdf.Rect(72, 72, 272, 272), stream=_tiny_png())
    return _pdf_bytes(document)


def _render_docx() -> bytes:
    document = docx.Document()
    properties = document.core_properties
    properties.title = "Synthetic ingestion fixture"
    properties.author = "ragg test fixtures"
    properties.last_modified_by = "ragg test fixtures"
    properties.created = datetime.datetime(2026, 1, 1, 0, 0, 0)
    properties.modified = datetime.datetime(2026, 1, 1, 0, 0, 0)
    properties.revision = 1
    for paragraph in DOCX_PARAGRAPHS:
        document.add_paragraph(paragraph)
    raw_buffer = io.BytesIO()
    document.save(raw_buffer)
    normalized = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw_buffer.getvalue())) as source_zip:
        with zipfile.ZipFile(normalized, "w", zipfile.ZIP_DEFLATED) as target_zip:
            for info in sorted(source_zip.infolist(), key=lambda item: item.filename):
                fixed = zipfile.ZipInfo(info.filename, date_time=(2026, 1, 1, 0, 0, 0))
                fixed.compress_type = zipfile.ZIP_DEFLATED
                fixed.external_attr = info.external_attr
                fixed.create_system = 0
                target_zip.writestr(fixed, source_zip.read(info.filename))
    return normalized.getvalue()


def _fixture_payloads() -> dict[str, bytes]:
    return {
        "plain_text.txt": ("\n\n".join(PLAIN_PARAGRAPHS) + "\n").encode("utf-8"),
        "long_prose.txt": LONG_PROSE_TEXT.encode("utf-8"),
        "text_single_page.pdf": _render_pdf(PDF_SINGLE_PAGES),
        "text_multi_page.pdf": _render_pdf(PDF_MULTI_PAGES),
        "table_multicolumn.pdf": _render_table_pdf(),
        "docx_prose.docx": _render_docx(),
        "image_only.pdf": _render_image_only_pdf(),
        "corrupt.pdf": CORRUPT_PDF_BYTES,
    }


def build_ground_truth() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "synthetic": True,
        "generated_by": "scripts/generate-ingestion-fixtures.py",
        "description": "Synthetic prose ingestion fixtures; no production or copyrighted content.",
        "fixtures": [
            {
                "name": "plain_text.txt",
                "media_type": "text/plain",
                "kind": "plain_text",
                "expected_result": "success",
                "failure_category": None,
                "expected_page_numbers": [],
                "locator_expectations": {
                    "page_number": None,
                    "paragraph_count": len(PLAIN_PARAGRAPHS),
                    "locator_type": "paragraphs",
                },
                "expected_markers": PLAIN_MARKERS,
                "expected_paragraphs": [
                    {"index": index, "text": text, "markers": []}
                    for index, text in enumerate(PLAIN_PARAGRAPHS, start=1)
                ],
            },
            {
                "name": "long_prose.txt",
                "media_type": "text/plain",
                "kind": "plain_text_long",
                "expected_result": "success",
                "failure_category": None,
                "expected_page_numbers": [],
                "locator_expectations": {
                    "page_number": None,
                    "paragraph_count": 1,
                    "locator_type": "paragraphs",
                },
                "expected_markers": ["LONG-MARKER-START", "LONG-MARKER-END"],
                "truncation_expected": True,
                "embedding_window_tokens": 512,
                "expected_min_chars": 5000,
                "note": "Synthetic text exceeds the 512-token bge window; embedding_text truncation verified with real tokenizer in later tasks.",
            },
            {
                "name": "text_single_page.pdf",
                "media_type": "application/pdf",
                "kind": "text_pdf_single_page",
                "expected_result": "success",
                "failure_category": None,
                "expected_page_numbers": [1],
                "locator_expectations": {
                    "page_number": 1,
                    "page_count": 1,
                    "observed_pages_only": True,
                },
                "expected_markers": PDF_SINGLE_MARKERS,
                "expected_pages": [
                    {"page_number": 1, "markers": PDF_SINGLE_MARKERS},
                ],
            },
            {
                "name": "text_multi_page.pdf",
                "media_type": "application/pdf",
                "kind": "text_pdf_multi_page",
                "expected_result": "success",
                "failure_category": None,
                "expected_page_numbers": [1, 2, 3],
                "locator_expectations": {
                    "page_count": 3,
                    "observed_pages_only": True,
                    "no_cross_page_chunks": True,
                },
                "expected_markers": [
                    marker for markers in PDF_MULTI_MARKERS_BY_PAGE.values() for marker in markers
                ],
                "expected_pages": [
                    {"page_number": page, "markers": markers}
                    for page, markers in PDF_MULTI_MARKERS_BY_PAGE.items()
                ],
            },
            {
                "name": "table_multicolumn.pdf",
                "media_type": "application/pdf",
                "kind": "table_multicolumn_pdf",
                "expected_result": "success",
                "failure_category": None,
                "table_extraction_deferred": True,
                "expected_page_numbers": [1],
                "locator_expectations": {
                    "page_number": 1,
                    "page_count": 1,
                    "best_effort_text_only": True,
                    "observed_pages_only": True,
                },
                "expected_markers": TABLE_MARKERS,
                "expected_pages": [{"page_number": 1, "markers": TABLE_MARKERS}],
                "note": "Synthetic two-column/table-like text fixture; table structure extraction is deferred to a later milestone.",
            },
            {
                "name": "docx_prose.docx",
                "media_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "kind": "docx_prose",
                "expected_result": "success",
                "failure_category": None,
                "expected_page_numbers": [],
                "locator_expectations": {
                    "page_number": None,
                    "paragraph_count": len(DOCX_PARAGRAPHS),
                    "locator_type": "paragraphs",
                    "expected_range": {"start": 1, "end": len(DOCX_PARAGRAPHS)},
                },
                "expected_markers": DOCX_MARKERS,
                "expected_paragraphs": [
                    {"index": index, "text": text, "markers": []}
                    for index, text in enumerate(DOCX_PARAGRAPHS, start=1)
                ],
            },
            {
                "name": "image_only.pdf",
                "media_type": "application/pdf",
                "kind": "image_only_pdf",
                "expected_result": "failure",
                "failure_category": "no_extractable_text",
                "expected_page_numbers": [],
                "locator_expectations": {
                    "page_number": None,
                    "page_count": 1,
                    "no_text": True,
                },
                "expected_markers": [],
                "note": "Single page containing only a synthetic raster image and no text layer; parser must fail with zero chunks.",
            },
            {
                "name": "corrupt.pdf",
                "media_type": "application/pdf",
                "kind": "corrupt_pdf",
                "expected_result": "failure",
                "failure_category": "corrupt_pdf",
                "expected_page_numbers": [],
                "locator_expectations": {"page_number": None, "open_fails": True},
                "expected_markers": [],
                "note": "Truncated/invalid PDF bytes; parser must fail closed with zero chunks.",
            },
        ],
    }


def _assert(condition: bool, message: str) -> None:
    if not condition:
        raise FixtureValidationError(message)


def _plain_paragraphs(text: str) -> list[str]:
    return [part.strip() for part in text.split("\n\n") if part.strip()]


def _validate_ground_truth_structure(truth: dict[str, Any]) -> dict[str, dict[str, Any]]:
    _assert(truth.get("schema_version") == 1, "schema_version must be 1")
    _assert(truth.get("synthetic") is True, "ground truth must mark fixtures synthetic")
    fixtures = truth.get("fixtures")
    _assert(isinstance(fixtures, list) and bool(fixtures), "fixtures list must be non-empty")
    by_name: dict[str, dict[str, Any]] = {}
    for entry in fixtures:
        _assert(isinstance(entry, dict), "fixture entry must be an object")
        name = entry.get("name")
        _assert(isinstance(name, str) and bool(name), "fixture name missing")
        _assert(name not in by_name, f"duplicate ground truth fixture {name!r}")
        _assert(Path(name).name == name, f"fixture name must not include path: {name!r}")
        _assert(entry.get("media_type"), f"{name}: media_type missing")
        _assert(entry.get("kind"), f"{name}: kind missing")
        expected_result = entry.get("expected_result")
        _assert(
            expected_result in {"success", "failure"},
            f"{name}: invalid expected_result",
        )
        failure_category = entry.get("failure_category")
        if expected_result == "failure":
            _assert(
                isinstance(failure_category, str) and bool(failure_category),
                f"{name}: failure fixture must declare failure_category",
            )
        else:
            _assert(failure_category is None, f"{name}: success fixture must not declare failure_category")
        by_name[name] = entry
    return by_name


def _validate_checksum(name: str, entry: dict[str, Any], data: bytes) -> None:
    expected_size = entry.get("size_bytes")
    if expected_size is not None:
        _assert(
            len(data) == expected_size,
            f"{name}: size mismatch (expected {expected_size}, got {len(data)})",
        )
    expected_sha = entry.get("sha256")
    if expected_sha is not None:
        actual_sha = hashlib.sha256(data).hexdigest()
        _assert(actual_sha == expected_sha, f"{name}: sha256 mismatch")


def _validate_fixture(name: str, entry: dict[str, Any], path: Path) -> None:
    _assert(path.is_file(), f"{name}: fixture file missing")
    data = path.read_bytes()
    _validate_checksum(name, entry, data)
    kind = entry["kind"]
    expected_result = entry["expected_result"]
    markers = entry.get("expected_markers", [])

    if kind in {"plain_text", "plain_text_long"}:
        text = path.read_text(encoding="utf-8")
        for marker in markers:
            _assert(marker in text, f"{name}: missing marker {marker!r}")
        paragraphs = _plain_paragraphs(text)
        expected_paragraphs = entry.get("expected_paragraphs", [])
        if expected_paragraphs:
            _assert(
                [p["text"] for p in expected_paragraphs] == paragraphs,
                f"{name}: plain paragraph texts do not match ground truth",
            )
            _assert(
                entry["locator_expectations"]["paragraph_count"] == len(paragraphs),
                f"{name}: paragraph count mismatch",
            )
        if kind == "plain_text_long":
            _assert(entry.get("truncation_expected") is True, f"{name}: truncation flag missing")
            _assert(
                len(text) >= entry.get("expected_min_chars", 0),
                f"{name}: long prose shorter than expected minimum",
            )
        return

    if kind in {"text_pdf_single_page", "text_pdf_multi_page", "table_multicolumn_pdf"}:
        document = pymupdf.open(path)
        try:
            page_numbers = [page.number + 1 for page in document if page.get_text().strip()]
            expected_pages = entry.get("expected_pages", [])
            _assert(
                page_numbers == entry.get("expected_page_numbers", []),
                f"{name}: observed text page numbers mismatch",
            )
            for expected_page in expected_pages:
                page = document[expected_page["page_number"] - 1]
                page_text = page.get_text()
                for marker in expected_page["markers"]:
                    _assert(marker in page_text, f"{name}: page {expected_page['page_number']} missing {marker!r}")
            all_text = "\n".join(page.get_text() for page in document)
            for marker in markers:
                _assert(marker in all_text, f"{name}: missing marker {marker!r}")
        finally:
            document.close()
        return

    if kind == "docx_prose":
        document = docx.Document(str(path))
        paragraphs = [paragraph.text for paragraph in document.paragraphs]
        expected_paragraphs = entry.get("expected_paragraphs", [])
        _assert(
            [p["text"] for p in expected_paragraphs] == paragraphs,
            f"{name}: DOCX paragraph texts do not match ground truth",
        )
        _assert(
            entry["locator_expectations"]["paragraph_count"] == len(paragraphs),
            f"{name}: DOCX paragraph count mismatch",
        )
        full_text = "\n".join(paragraphs)
        for marker in markers:
            _assert(marker in full_text, f"{name}: missing marker {marker!r}")
        _assert(
            entry["locator_expectations"]["expected_range"]
            == {"start": 1, "end": len(paragraphs)},
            f"{name}: expected paragraph range mismatch",
        )
        return

    if kind == "image_only_pdf":
        _assert(expected_result == "failure", f"{name}: image-only must expect failure")
        document = pymupdf.open(path)
        try:
            _assert(document.page_count == 1, f"{name}: expected one page")
            page = document[0]
            _assert(page.get_text().strip() == "", f"{name}: image-only PDF contains text")
            _assert(len(page.get_images(full=True)) >= 1, f"{name}: image-only PDF has no image")
        finally:
            document.close()
        return

    if kind == "corrupt_pdf":
        _assert(expected_result == "failure", f"{name}: corrupt PDF must expect failure")
        _assert(entry["failure_category"] == "corrupt_pdf", f"{name}: wrong failure category")
        _assert(data.startswith(b"%PDF-"), f"{name}: corrupt fixture should look like truncated PDF")
        failed = False
        try:
            document = pymupdf.open(path)
        except Exception:
            failed = True
        else:
            document.close()
        _assert(failed, f"{name}: corrupt PDF unexpectedly opened")
        return

    raise FixtureValidationError(f"{name}: unsupported fixture kind {kind!r}")


def validate_all(fixtures_dir: Path = FIXTURES_DIR) -> list[str]:
    ground_truth_path = fixtures_dir / "ground_truth.json"
    _assert(ground_truth_path.is_file(), f"ground truth missing: {ground_truth_path.name}")
    truth = json.loads(ground_truth_path.read_text(encoding="utf-8"))
    by_name = _validate_ground_truth_structure(truth)
    expected_files = set(by_name) | {"ground_truth.json"}
    actual_files = {
        path.name
        for path in fixtures_dir.iterdir()
        if path.is_file() and not path.name.startswith(".")
    }
    _assert(
        actual_files == expected_files,
        f"fixture directory files mismatch: expected={sorted(expected_files)} actual={sorted(actual_files)}",
    )
    for name, entry in sorted(by_name.items()):
        _validate_fixture(name, entry, fixtures_dir / name)
    return sorted(by_name)


def write_all(fixtures_dir: Path = FIXTURES_DIR) -> list[str]:
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    payloads = _fixture_payloads()
    for name, payload in payloads.items():
        (fixtures_dir / name).write_bytes(payload)
    truth = build_ground_truth()
    for entry in truth["fixtures"]:
        payload = payloads[entry["name"]]
        entry["size_bytes"] = len(payload)
        entry["sha256"] = hashlib.sha256(payload).hexdigest()
    (fixtures_dir / "ground_truth.json").write_text(
        json.dumps(truth, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return validate_all(fixtures_dir)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate committed fixtures against ground truth without writing",
    )
    args = parser.parse_args(argv)
    try:
        names = validate_all() if args.check else write_all()
    except FixtureValidationError as exc:
        print(f"generate-ingestion-fixtures: FAILED: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - fail loudly with safe summary
        print(
            f"generate-ingestion-fixtures: FAILED ({type(exc).__name__})",
            file=sys.stderr,
        )
        return 1
    action = "check ok" if args.check else "wrote"
    print(f"generate-ingestion-fixtures: {action} ({len(names)} fixtures)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
