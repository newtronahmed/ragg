"""Unit tests for GLiNER fixed-schema extraction and deterministic normalization.

No real GLiNER model load/download happens in unit tests; deterministic fake
extractors/model factories are injected. Real model load is verified in
integration tasks (21A/23A).
"""

from __future__ import annotations

import builtins
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import pytest

from app.core.config import Settings
from app.ingestion.entities import (
    EntityConfigurationError,
    EntityExtractionError,
    EntityInputError,
    EntityLoadError,
    EntityOutputError,
    ExtractedEntity,
    GlinerEntityExtractor,
    normalize_date,
    normalize_entity,
    normalize_money,
)
from app.ingestion.model_config import (
    GLINER_ALLOW_PATTERNS,
    GLINER_LABEL_TO_TYPE,
    GLINER_MODEL_ID,
    GLINER_MODEL_LABELS,
    GLINER_MODEL_REVISION,
    GLINER_ONNX_FILE,
)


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
    }
    env.update({key: str(value) for key, value in overrides.items()})
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return Settings(_env_file=None)  # type: ignore[call-arg]


def test_fixed_schema_extraction_maps_types_and_preserves_offsets() -> None:
    content = "Acme Corp on 14 March 2026 for USD 1250.50 ref SKU-42"
    spans = {
        "organization": "Acme Corp",
        "date": "14 March 2026",
        "money": "USD 1250.50",
        "reference id": "SKU-42",
    }
    calls: list[tuple[str, tuple[str, ...]]] = []

    def fake_extract(text: str, labels: Sequence[str]) -> list[dict[str, Any]]:
        calls.append((text, tuple(labels)))
        results: list[dict[str, Any]] = []
        for label, raw in spans.items():
            start = content.index(raw)
            results.append(
                {
                    "text": raw,
                    "label": label,
                    "score": 0.9,
                    "start": start,
                    "end": start + len(raw),
                }
            )
        return results

    extractor = GlinerEntityExtractor(extract_fn=fake_extract)
    entities = extractor.extract_entities(content)
    assert calls == [(content, GLINER_MODEL_LABELS)]
    assert tuple(GLINER_MODEL_LABELS) == (
        "organization",
        "date",
        "money",
        "reference id",
    )
    assert {entity.type for entity in entities} == set(GLINER_LABEL_TO_TYPE.values())
    assert len(entities) == 4
    assert [entity.start_offset for entity in entities] == sorted(
        entity.start_offset for entity in entities
    )
    by_type = {entity.type: entity for entity in entities}
    for label, raw in spans.items():
        entity = by_type[GLINER_LABEL_TO_TYPE[label]]
        assert entity.raw_text == raw
        assert content[entity.start_offset : entity.end_offset] == raw
    assert by_type["organizations"].normalized is None
    assert by_type["reference_ids"].normalized is None
    assert by_type["dates"].normalized == {"date": "2026-03-14"}
    assert by_type["monetary_values"].normalized == {"amount": 1250.5, "currency": "USD"}
    assert isinstance(by_type["organizations"], ExtractedEntity)
    with pytest.raises(FrozenInstanceError):
        by_type["organizations"].raw_text = "mutated"  # type: ignore[misc]


def test_empty_results_and_blank_content() -> None:
    calls: list[str] = []

    def fake_extract(text: str, labels: Sequence[str]) -> list[dict[str, Any]]:
        calls.append(text)
        return []

    extractor = GlinerEntityExtractor(extract_fn=fake_extract)
    assert extractor.extract_entities("Synthetic text without entities.") == ()
    assert calls == ["Synthetic text without entities."]
    assert extractor.extract_entities("   \n\t ") == ()
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-03-14", {"date": "2026-03-14"}),
        ("2026/03/14", {"date": "2026-03-14"}),
        ("March 14, 2026", {"date": "2026-03-14"}),
        ("Mar 14, 2026", {"date": "2026-03-14"}),
        ("march 14 2026", {"date": "2026-03-14"}),
        ("14 March 2026", {"date": "2026-03-14"}),
        ("14th of March, 2026", {"date": "2026-03-14"}),
        ("14/03/2026", {"date": "2026-03-14"}),
        ("03/14/2026", {"date": "2026-03-14"}),
        ("03/03/2026", {"date": "2026-03-03"}),
        ("Feb 29, 2024", {"date": "2024-02-29"}),
    ],
)
def test_unambiguous_dates_normalize_to_iso(raw: str, expected: dict[str, str]) -> None:
    assert normalize_date(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "03/04/2026",
        "2026-13-01",
        "2026-02-29",
        "Feb 29, 2025",
        "March 2026",
        "14 March",
        "2026-03-14 extra",
        "14-03-2026 extra text",
        "",
        "   ",
        "not a date",
    ],
)
def test_ambiguous_or_invalid_dates_stay_null(raw: str) -> None:
    assert normalize_date(raw) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("$12,500.00 USD", {"amount": 12500.0, "currency": "USD"}),
        ("$1,000", {"amount": 1000.0, "currency": "USD"}),
        ("€450.50", {"amount": 450.5, "currency": "EUR"}),
        ("£1,000", {"amount": 1000.0, "currency": "GBP"}),
        ("¥500", {"amount": 500.0, "currency": "JPY"}),
        ("USD 450", {"amount": 450.0, "currency": "USD"}),
        ("450 euros", {"amount": 450.0, "currency": "EUR"}),
        ("Payment of 450 euros", {"amount": 450.0, "currency": "EUR"}),
        ("12,500 USD", {"amount": 12500.0, "currency": "USD"}),
        ("USD -25.50", {"amount": -25.5, "currency": "USD"}),
        ("-$100", {"amount": -100.0, "currency": "USD"}),
        ("-€450.50", {"amount": -450.5, "currency": "EUR"}),
        ("-£1,000", {"amount": -1000.0, "currency": "GBP"}),
        ("-US$50", {"amount": -50.0, "currency": "USD"}),
        ("-100 USD", {"amount": -100.0, "currency": "USD"}),
        ("C$100", {"amount": 100.0, "currency": "CAD"}),
        ("A$250.25", {"amount": 250.25, "currency": "AUD"}),
        ("HK$50", {"amount": 50.0, "currency": "HKD"}),
        ("for$100", {"amount": 100.0, "currency": "USD"}),
        ("totals$100", {"amount": 100.0, "currency": "USD"}),
    ],
)
def test_explicit_currency_money_normalizes(raw: str, expected: dict[str, Any]) -> None:
    assert normalize_money(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "12,500.00",
        "450",
        "USD 100 EUR",
        "USD",
        "abc",
        "",
        "   ",
        "USD abc",
        "Payment of 450",
        "450,50 EUR",
        "1.234,56 EUR",
        "12,50 USD",
        "1,000,00 USD",
        "$5 and $10",
        "$10M",
        "$2.5K",
        "$1.2B",
        "$5 million",
        "EUR 3.4bn",
        "GBP 2 billion",
        "($100)",
        "(USD 100)",
        "Payment of -$100",
        "USD 100 - fee",
    ],
)
def test_money_without_explicit_or_unambiguous_currency_stays_null(raw: str) -> None:
    assert normalize_money(raw) is None


def test_entity_type_normalization_contract() -> None:
    assert normalize_entity("organizations", "Acme Synthetic Corp") is None
    assert normalize_entity("reference_ids", "SKU-42") is None
    assert normalize_entity("dates", "March 14, 2026") == {"date": "2026-03-14"}
    assert normalize_entity("monetary_values", "12.50 USD") == {
        "amount": 12.5,
        "currency": "USD",
    }
    with pytest.raises(ValueError):
        normalize_entity("person", "John Smith")


def test_non_ascii_offsets_preserve_character_slices() -> None:
    content = "😀 Café Société paid €450 on 14 March 2026."
    spans = {
        "organization": "Café Société",
        "money": "€450",
        "date": "14 March 2026",
    }
    raw_entities = []
    for label, raw in spans.items():
        start = content.index(raw)
        raw_entities.append(
            {
                "text": raw,
                "label": label,
                "score": 0.8,
                "start": start,
                "end": start + len(raw),
            }
        )
    extractor = GlinerEntityExtractor(extract_fn=lambda text, labels: raw_entities)
    entities = extractor.extract_entities(content)
    assert len(entities) == 3
    for entity in entities:
        assert content[entity.start_offset : entity.end_offset] == entity.raw_text
    organizations = next(entity for entity in entities if entity.type == "organizations")
    assert organizations.raw_text == "Café Société"
    assert organizations.start_offset == content.index("Café Société")
    dates = next(entity for entity in entities if entity.type == "dates")
    assert dates.normalized == {"date": "2026-03-14"}
    money = next(entity for entity in entities if entity.type == "monetary_values")
    assert money.normalized == {"amount": 450.0, "currency": "EUR"}
    # Emoji contributes one Python character to offsets before the entity.
    assert content.encode().index("Café Société".encode()) != organizations.start_offset


def test_invalid_spans_unknown_labels_and_duplicates_are_deterministically_rejected() -> None:
    content = "Acme Corp paid USD 100 on 14 March 2026 and SKU-9."
    acme_start = content.index("Acme Corp")
    usd_start = content.index("USD 100")
    date_start = content.index("14 March 2026")
    sku_start = content.index("SKU-9")
    raw_output: list[Any] = [
        {
            "text": "Acme Corp",
            "label": "organization",
            "start": acme_start,
            "end": acme_start + 9,
            "score": 0.5,
        },
        # duplicate of the entity above with higher score: still one row
        {
            "text": "Acme Corp",
            "label": "organization",
            "start": acme_start,
            "end": acme_start + 9,
            "score": 0.95,
        },
        {"text": "USD 100", "label": "money", "start": usd_start, "end": usd_start + 7},
        {
            "text": "14 March 2026",
            "label": "date",
            "start": date_start,
            "end": date_start + 13,
            "score": 0.9,
        },
        {
            "text": "SKU-9",
            "label": "reference id",
            "start": sku_start,
            "end": sku_start + 5,
            "score": 0.7,
        },
        # rejected spans / labels / malformed entries:
        {"text": "Acme", "label": "organization", "start": -1, "end": 4},
        {
            "text": "Acme Corp",
            "label": "organization",
            "start": acme_start,
            "end": len(content) + 5,
        },
        {"text": "Acme Corp", "label": "organization", "start": acme_start, "end": acme_start},
        {
            "text": "Acme Corp",
            "label": "organization",
            "start": acme_start + 5,
            "end": acme_start + 4,
        },
        {"text": "Wrong text", "label": "organization", "start": acme_start, "end": acme_start + 9},
        {"text": "Acme Corp", "label": "person", "start": acme_start, "end": acme_start + 9},
        {
            "text": "Acme Corp",
            "label": "organization",
            "start": float(acme_start),
            "end": acme_start + 9,
        },
        {"text": "Acme Corp", "label": "organization", "start": True, "end": acme_start + 9},
        {"label": "organization", "start": acme_start, "end": acme_start + 9},
        "not-a-mapping",
        None,
    ]
    extractor = GlinerEntityExtractor(extract_fn=lambda text, labels: raw_output)
    entities = extractor.extract_entities(content)
    assert [entity.type for entity in entities] == [
        "organizations",
        "monetary_values",
        "dates",
        "reference_ids",
    ]
    assert len(entities) == 4
    for entity in entities:
        assert 0 <= entity.start_offset < entity.end_offset <= len(content)
        assert content[entity.start_offset : entity.end_offset] == entity.raw_text
    rerun = extractor.extract_entities(content)
    assert entities == rerun


@pytest.mark.parametrize(
    "bad_output",
    [None, "not a list", "", {"text": "x", "label": "organization", "start": 0, "end": 1}, 42],
)
def test_malformed_top_level_output_raises_output_error(bad_output: Any) -> None:
    extractor = GlinerEntityExtractor(extract_fn=lambda text, labels: bad_output)
    with pytest.raises(EntityOutputError):
        extractor.extract_entities("Acme Corp signed a document.")


@pytest.mark.parametrize("bad_content", [None, 123, b"bytes"])
def test_input_validation_rejects_non_text(bad_content: Any) -> None:
    extractor = GlinerEntityExtractor(extract_fn=lambda text, labels: [])
    with pytest.raises(EntityInputError):
        extractor.extract_entities(bad_content)


def test_extraction_errors_are_typed_and_sanitized() -> None:
    secret = "SENSITIVE-DOCUMENT-ENTITY-CONTENT"

    def fail_extract(text: str, labels: Sequence[str]) -> Any:
        raise RuntimeError(f"{secret} {text}")

    extractor = GlinerEntityExtractor(extract_fn=fail_extract)
    with pytest.raises(EntityExtractionError) as error:
        extractor.extract_entities(secret)
    assert "entity extraction failed (RuntimeError)" in str(error.value)
    assert secret not in str(error.value)


def test_lazy_loader_uses_pinned_model_cache_revision_and_fixed_labels(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    settings = make_settings(monkeypatch, tmp_path)
    factory_calls: list[dict[str, Any]] = []
    model_instance = FakeModel()

    def fake_model_factory(**kwargs: Any) -> FakeModel:
        factory_calls.append(kwargs)
        return model_instance

    extractor = GlinerEntityExtractor(settings, model_factory=fake_model_factory)
    assert factory_calls == []
    content = "Acme Corp paid USD 100 on 14 March 2026."
    entities = extractor.extract_entities(content)
    assert len(entities) == 3
    assert factory_calls == [
        {
            "model_id": GLINER_MODEL_ID,
            "onnx_path": GLINER_ONNX_FILE,
            "execution_provider": "cpu",
            "revision": GLINER_MODEL_REVISION,
            "cache_dir": str(settings.model_cache_dir),
            "allow_patterns": list(GLINER_ALLOW_PATTERNS),
        }
    ]
    assert len(model_instance.calls) == 1
    assert model_instance.calls[0][0] == content
    assert model_instance.calls[0][1] == list(GLINER_MODEL_LABELS)
    assert model_instance.calls[0][1] != ["organizations", "dates"]  # fixed raw labels only

    extractor.extract_entities("Another synthetic sentence with Acme Corp.")
    assert len(factory_calls) == 1
    assert len(model_instance.calls) == 2
    assert all(call[1] == list(GLINER_MODEL_LABELS) for call in model_instance.calls)


class FakeModel:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []

    def predict_entities(self, text: str, labels: Sequence[str]) -> list[dict[str, Any]]:
        label_list = list(labels)
        self.calls.append((text, label_list))
        results: list[dict[str, Any]] = []
        for raw, label in (
            ("Acme Corp", "organization"),
            ("USD 100", "money"),
            ("14 March 2026", "date"),
        ):
            if raw in text and label in label_list:
                start = text.index(raw)
                results.append(
                    {
                        "text": raw,
                        "label": label,
                        "score": 0.9,
                        "start": start,
                        "end": start + len(raw),
                    }
                )
        return results


def test_wrapper_rejects_model_configuration_drift(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    for override in (
        {"GLINER_MODEL_ID": "other/gliner"},
        {"GLINER_MODEL_REVISION": "deadbeef" * 5},
    ):
        settings = make_settings(monkeypatch, tmp_path, **override)
        called = False

        def fake_factory(**kwargs: Any) -> FakeModel:
            nonlocal called
            called = True
            return FakeModel()

        with pytest.raises(EntityConfigurationError, match="pinned"):
            GlinerEntityExtractor(settings, model_factory=fake_factory)
        assert called is False


def test_wrapper_load_failures_are_loud_typed_and_sanitized(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    secret = "SENSITIVE-MODEL-LOAD-DETAIL"
    settings = make_settings(monkeypatch, tmp_path)

    def fail_factory(**kwargs: Any) -> Any:
        raise RuntimeError(secret)

    extractor = GlinerEntityExtractor(settings, model_factory=fail_factory)
    with pytest.raises(EntityLoadError) as error:
        extractor.extract_entities("Acme Corp signed a contract.")
    assert "RuntimeError" in str(error.value)
    assert secret not in str(error.value)

    real_import = builtins.__import__

    def fail_fast_gliner_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "fast_gliner":
            raise ImportError(secret)
        return real_import(name, *args, **kwargs)

    extractor = GlinerEntityExtractor(settings)
    monkeypatch.setattr(builtins, "__import__", fail_fast_gliner_import)
    with pytest.raises(EntityLoadError) as import_error:
        extractor.extract_entities("Acme Corp signed a contract.")
    assert "ImportError" in str(import_error.value)
    assert secret not in str(import_error.value)


def test_wrapper_configuration_requirements() -> None:
    with pytest.raises(EntityConfigurationError):
        GlinerEntityExtractor()
    extractor = GlinerEntityExtractor(extract_fn=lambda text, labels: [])
    assert extractor.extract_entities("Synthetic sentence.") == ()


def test_lazy_loader_is_thread_safe(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    settings = make_settings(monkeypatch, tmp_path)
    load_count = 0
    count_lock = threading.Lock()

    def fake_factory(**kwargs: Any) -> FakeModel:
        nonlocal load_count
        with count_lock:
            load_count += 1
        threading.Event().wait(0.05)
        return FakeModel()

    extractor = GlinerEntityExtractor(settings, model_factory=fake_factory)
    workers = 4
    barrier = threading.Barrier(workers)

    def worker(index: int) -> tuple[ExtractedEntity, ...]:
        barrier.wait(timeout=5)
        return extractor.extract_entities(f"Acme Corp signed contract {index} on 14 March 2026.")

    with ThreadPoolExecutor(max_workers=workers) as executor:
        results = list(executor.map(worker, range(workers)))
    assert load_count == 1
    assert all(len(entities) == 2 for entities in results)
