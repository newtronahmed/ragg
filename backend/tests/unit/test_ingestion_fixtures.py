"""Unit tests validating committed synthetic ingestion fixtures and ground truth."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import docx
import pymupdf
import pytest

ROOT_DIR = Path(__file__).resolve().parents[3]
FIXTURES_DIR = ROOT_DIR / "tests" / "fixtures" / "ingestion"
GROUND_TRUTH_PATH = FIXTURES_DIR / "ground_truth.json"
GENERATOR = ROOT_DIR / "scripts" / "generate-ingestion-fixtures.py"


def load_ground_truth() -> dict[str, object]:
    return json.loads(GROUND_TRUTH_PATH.read_text(encoding="utf-8"))


def fixture_entries() -> dict[str, dict[str, object]]:
    truth = load_ground_truth()
    fixtures = truth["fixtures"]
    assert isinstance(fixtures, list)
    return {str(entry["name"]): entry for entry in fixtures if isinstance(entry, dict)}


def test_ground_truth_is_synthetic_and_lists_all_fixture_files() -> None:
    truth = load_ground_truth()
    assert truth["schema_version"] == 1
    assert truth["synthetic"] is True
    assert "no production or copyrighted content" in str(truth["description"])
    entries = fixture_entries()
    assert list(entries) == [
        "plain_text.txt",
        "long_prose.txt",
        "text_single_page.pdf",
        "text_multi_page.pdf",
        "table_multicolumn.pdf",
        "docx_prose.docx",
        "image_only.pdf",
        "corrupt.pdf",
    ]
    actual_files = {
        path.name
        for path in FIXTURES_DIR.iterdir()
        if path.is_file() and not path.name.startswith(".")
    }
    assert actual_files == set(entries) | {"ground_truth.json"}
    for name, entry in entries.items():
        assert Path(name).name == name
        assert entry["media_type"]
        assert entry["kind"]
        assert entry["expected_result"] in {"success", "failure"}
        if entry["expected_result"] == "failure":
            assert entry["failure_category"]
        else:
            assert entry["failure_category"] is None
        payload = (FIXTURES_DIR / name).read_bytes()
        assert entry["size_bytes"] == len(payload)
        assert entry["sha256"] == hashlib.sha256(payload).hexdigest()


def test_plain_text_fixtures_match_markers_and_paragraphs() -> None:
    entries = fixture_entries()
    for name in ("plain_text.txt", "long_prose.txt"):
        entry = entries[name]
        text = (FIXTURES_DIR / name).read_text(encoding="utf-8")
        for marker in entry["expected_markers"]:
            assert marker in text
        paragraphs = [part.strip() for part in text.split("\n\n") if part.strip()]
        expected_paragraphs = entry.get("expected_paragraphs", [])
        if expected_paragraphs:
            assert [p["text"] for p in expected_paragraphs] == paragraphs
        locators = entry["locator_expectations"]
        assert locators["page_number"] is None
        assert locators["paragraph_count"] == len(paragraphs)

    long_entry = entries["long_prose.txt"]
    long_text = (FIXTURES_DIR / "long_prose.txt").read_text(encoding="utf-8")
    assert long_entry["truncation_expected"] is True
    assert long_entry["embedding_window_tokens"] == 512
    assert len(long_text) >= long_entry["expected_min_chars"]
    assert len(long_text) > 512 * 4  # comfortably beyond a 512-token window


def test_pdf_text_fixtures_observed_pages_and_markers() -> None:
    entries = fixture_entries()
    for name in ("text_single_page.pdf", "text_multi_page.pdf"):
        entry = entries[name]
        document = pymupdf.open(FIXTURES_DIR / name)
        try:
            expected_pages = entry["expected_pages"]
            assert document.page_count == len(expected_pages)
            observed_pages = [page.number + 1 for page in document if page.get_text().strip()]
            assert observed_pages == entry["expected_page_numbers"]
            for expected_page in expected_pages:
                page_text = document[expected_page["page_number"] - 1].get_text()
                for marker in expected_page["markers"]:
                    assert marker in page_text
            all_text = "\n".join(page.get_text() for page in document)
            for marker in entry["expected_markers"]:
                assert marker in all_text
        finally:
            document.close()

    multi = entries["text_multi_page.pdf"]
    assert multi["expected_page_numbers"] == [1, 2, 3]
    assert multi["locator_expectations"]["no_cross_page_chunks"] is True
    pdf_path = FIXTURES_DIR / "text_multi_page.pdf"
    pdf_bytes = pdf_path.read_bytes()
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 500


def test_table_multicolumn_pdf_fixture_is_best_effort_text() -> None:
    entry = fixture_entries()["table_multicolumn.pdf"]
    assert entry["kind"] == "table_multicolumn_pdf"
    assert entry["expected_result"] == "success"
    assert entry["table_extraction_deferred"] is True
    document = pymupdf.open(FIXTURES_DIR / "table_multicolumn.pdf")
    try:
        assert document.page_count == 1
        page_text = document[0].get_text()
        assert page_text.strip()
        for marker in entry["expected_markers"]:
            assert marker in page_text
    finally:
        document.close()


def test_docx_fixture_paragraph_ranges_match_ground_truth() -> None:
    entry = fixture_entries()["docx_prose.docx"]
    document = docx.Document(str(FIXTURES_DIR / "docx_prose.docx"))
    paragraphs = [paragraph.text for paragraph in document.paragraphs]
    expected_paragraphs = entry["expected_paragraphs"]
    assert [p["text"] for p in expected_paragraphs] == paragraphs
    locators = entry["locator_expectations"]
    assert locators["page_number"] is None
    assert locators["paragraph_count"] == len(paragraphs) == 5
    assert locators["locator_type"] == "paragraphs"
    assert locators["expected_range"] == {"start": 1, "end": 5}
    full_text = "\n".join(paragraphs)
    for marker in entry["expected_markers"]:
        assert marker in full_text


def test_image_only_pdf_has_no_text_but_contains_image() -> None:
    entry = fixture_entries()["image_only.pdf"]
    assert entry["expected_result"] == "failure"
    assert entry["failure_category"] == "no_extractable_text"
    assert entry["locator_expectations"]["no_text"] is True
    document = pymupdf.open(FIXTURES_DIR / "image_only.pdf")
    try:
        assert document.page_count == 1
        page = document[0]
        assert page.get_text().strip() == ""
        assert len(page.get_images(full=True)) >= 1
    finally:
        document.close()


def test_corrupt_pdf_fixture_fails_to_open() -> None:
    entry = fixture_entries()["corrupt.pdf"]
    assert entry["expected_result"] == "failure"
    assert entry["failure_category"] == "corrupt_pdf"
    assert entry["locator_expectations"]["open_fails"] is True
    path = FIXTURES_DIR / "corrupt.pdf"
    raw = path.read_bytes()
    assert raw.startswith(b"%PDF-")
    assert len(raw) < 200
    with pytest.raises(pymupdf.FileDataError):
        pymupdf.open(path)


def test_generator_check_mode_validates_committed_fixtures() -> None:
    result = subprocess.run(
        [sys.executable, str(GENERATOR), "--check"],
        cwd=ROOT_DIR / "backend",
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "generate-ingestion-fixtures: check ok (8 fixtures)" in result.stdout
    assert result.stderr == ""
