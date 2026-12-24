"""GLiNER ONNX CPU fixed-schema extraction with deterministic normalization.

Only the pinned GLiNER model/labels are used. Entities preserve raw model text
and validated character offsets into chunk content; out-of-range/inconsistent
spans are deterministically rejected so invalid rows can never be emitted.
Normalization is deterministic only: unambiguous dates -> ISO,
explicit-currency money -> {amount, currency}, other types -> null.
"""

from __future__ import annotations

import datetime
import math
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from numbers import Integral
from typing import Any

from app.core.config import Settings
from app.ingestion.model_config import (
    GLINER_ALLOW_PATTERNS,
    GLINER_LABEL_TO_TYPE,
    GLINER_MODEL_ID,
    GLINER_MODEL_LABELS,
    GLINER_MODEL_REVISION,
    GLINER_ONNX_FILE,
)

CANONICAL_ENTITY_TYPES = frozenset(GLINER_LABEL_TO_TYPE.values())

_MONTHS = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}

_ISO_DATE = re.compile(r"(?P<year>\d{4})(?P<sep>[-/])(?P<month>\d{1,2})(?P=sep)(?P<day>\d{1,2})")
_MONTH_NAME_DATE = re.compile(
    r"(?P<month>[A-Za-z]+)\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<year>\d{4})"
)
_DAY_MONTH_NAME_DATE = re.compile(
    r"(?P<day>\d{1,2})(?:st|nd|rd|th)?(?:\s+of)?\s+(?P<month>[A-Za-z]+)\.?,?\s+(?P<year>\d{4})"
)
_NUMERIC_DATE = re.compile(
    r"(?P<first>\d{1,2})(?P<sep>[/-])(?P<second>\d{1,2})(?P=sep)(?P<year>\d{4})"
)

_CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY"}
_PREFIXED_CURRENCY_SYMBOLS = {
    "US$": "USD",
    "CA$": "CAD",
    "C$": "CAD",
    "AU$": "AUD",
    "A$": "AUD",
    "HK$": "HKD",
    "NZ$": "NZD",
    "S$": "SGD",
    "R$": "BRL",
}
_CURRENCY_WORDS = {
    "usd": "USD",
    "dollar": "USD",
    "dollars": "USD",
    "eur": "EUR",
    "euro": "EUR",
    "euros": "EUR",
    "gbp": "GBP",
    "pound": "GBP",
    "pounds": "GBP",
    "jpy": "JPY",
    "yen": "JPY",
    "cad": "CAD",
    "aud": "AUD",
    "hkd": "HKD",
    "nzd": "NZD",
    "sgd": "SGD",
    "brl": "BRL",
    "chf": "CHF",
    "inr": "INR",
    "cny": "CNY",
}
_CURRENCY_WORDS_PATTERN = re.compile(
    r"\b(" + "|".join(sorted(_CURRENCY_WORDS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)
_PREFIXED_CURRENCY_PATTERNS = tuple(
    (
        re.compile(r"(?<![A-Za-z])" + re.escape(prefix), re.IGNORECASE),
        code,
    )
    for prefix, code in sorted(
        _PREFIXED_CURRENCY_SYMBOLS.items(),
        key=lambda item: len(item[0]),
        reverse=True,
    )
)
_AMOUNT_PATTERN = re.compile(r"(?<![\d.,])(-?\d[\d,]*(?:\.\d+)?)(?![\d.,])")
_US_AMOUNT_SHAPE = re.compile(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?")
_PLAIN_AMOUNT_SHAPE = re.compile(r"-?\d+(?:\.\d+)?")
_SCALE_SUFFIX_PATTERN = re.compile(
    r"^\s*(?:k|m|b|mn|bn|thousand|million|billion|trillion)\b",
    re.IGNORECASE,
)


class EntityExtractionError(Exception):
    """Base class for safe, typed entity extraction errors."""


class EntityLoadError(EntityExtractionError):
    """Pinned GLiNER model loading failed."""


class EntityConfigurationError(EntityExtractionError, ValueError):
    """Invalid extractor/model configuration."""


class EntityInputError(EntityExtractionError, ValueError):
    """Invalid chunk content input."""


class EntityOutputError(EntityExtractionError, ValueError):
    """Malformed top-level GLiNER output."""


@dataclass(frozen=True)
class ExtractedEntity:
    """One validated/normalized entity row for chunk_entities."""

    type: str
    raw_text: str
    normalized: dict[str, Any] | None
    start_offset: int
    end_offset: int


def _valid_date(year: int, month: int, day: int) -> datetime.date | None:
    try:
        return datetime.date(year, month, day)
    except ValueError:
        return None


def _month_number(month_text: str) -> int | None:
    return _MONTHS.get(month_text.strip().lower().rstrip("."))


def normalize_date(raw_text: str) -> dict[str, Any] | None:
    """Normalize an unambiguous date expression to ISO YYYY-MM-DD or return None."""
    if not isinstance(raw_text, str):
        return None
    text = raw_text.strip()
    if not text:
        return None

    match = _ISO_DATE.fullmatch(text)
    if match is not None:
        date = _valid_date(
            int(match.group("year")),
            int(match.group("month")),
            int(match.group("day")),
        )
        return {"date": date.isoformat()} if date is not None else None

    match = _MONTH_NAME_DATE.fullmatch(text)
    if match is not None:
        month = _month_number(match.group("month"))
        if month is None:
            return None
        date = _valid_date(int(match.group("year")), month, int(match.group("day")))
        return {"date": date.isoformat()} if date is not None else None

    match = _DAY_MONTH_NAME_DATE.fullmatch(text)
    if match is not None:
        month = _month_number(match.group("month"))
        if month is None:
            return None
        date = _valid_date(int(match.group("year")), month, int(match.group("day")))
        return {"date": date.isoformat()} if date is not None else None

    match = _NUMERIC_DATE.fullmatch(text)
    if match is not None:
        first = int(match.group("first"))
        second = int(match.group("second"))
        year = int(match.group("year"))
        if first > 12 and second <= 12:
            day, month = first, second
        elif second > 12 and first <= 12:
            month, day = first, second
        elif first == second:
            month = day = first
        else:
            # Ambiguous DD/MM/YYYY vs MM/DD/YYYY.
            return None
        date = _valid_date(year, month, day)
        return {"date": date.isoformat()} if date is not None else None

    # Month-year or day-month without a full unambiguous date stays null.
    return None


def normalize_money(raw_text: str) -> dict[str, Any] | None:
    """Normalize money only when an explicit, unambiguous currency is present."""
    if not isinstance(raw_text, str):
        return None
    text = raw_text.strip()
    if not text:
        return None
    if "(" in text or ")" in text:
        # Accounting parentheses are ambiguous here; never silently flip a sign.
        return None

    negative = False
    if text.startswith("-"):
        negative = True
        text = text[1:].lstrip()
        if not text or text.startswith("-"):
            return None

    currencies: set[str] = set()
    symbol_scan_text = text
    for pattern, code in _PREFIXED_CURRENCY_PATTERNS:
        if pattern.search(symbol_scan_text):
            currencies.add(code)
            symbol_scan_text = pattern.sub(" ", symbol_scan_text)
    for symbol, code in _CURRENCY_SYMBOLS.items():
        if symbol in symbol_scan_text:
            currencies.add(code)
    for match in _CURRENCY_WORDS_PATTERN.finditer(text):
        currencies.add(_CURRENCY_WORDS[match.group(1).lower()])
    if len(currencies) != 1:
        return None
    currency = next(iter(currencies))

    amounts = list(_AMOUNT_PATTERN.finditer(text))
    if len(amounts) != 1:
        return None
    amount_match = amounts[0]
    amount_text = amount_match.group(1)
    if amount_text.startswith("-"):
        if negative:
            return None
        negative = True
        amount_text = amount_text[1:]
    if not (_US_AMOUNT_SHAPE.fullmatch(amount_text) or _PLAIN_AMOUNT_SHAPE.fullmatch(amount_text)):
        # Comma-decimal/ambiguous shapes stay null instead of guessing a scale.
        return None
    if _SCALE_SUFFIX_PATTERN.match(text[amount_match.end(1) :]):
        # Never drop compact/word scale suffixes like $10M or $5 million.
        return None
    remainder = text[: amount_match.start(1)] + text[amount_match.end(1) :]
    if "-" in remainder:
        # A minus sign not attached to the amount is not guessed.
        return None
    cleaned_amount = amount_text.replace(",", "")
    try:
        amount = Decimal(cleaned_amount)
    except InvalidOperation:
        return None
    if not amount.is_finite():
        return None
    amount_float = float(amount)
    if not math.isfinite(amount_float):
        return None
    if negative:
        amount_float = -amount_float
    return {"amount": amount_float, "currency": currency}


def normalize_entity(entity_type: str, raw_text: str) -> dict[str, Any] | None:
    """Deterministically normalize one canonical entity type; raw text is preserved separately."""
    if entity_type not in CANONICAL_ENTITY_TYPES:
        raise ValueError(f"unsupported entity type: {entity_type}")
    if entity_type == "dates":
        return normalize_date(raw_text)
    if entity_type == "monetary_values":
        return normalize_money(raw_text)
    # organizations / reference_ids have no unambiguous deterministic normalization.
    return None


def _parse_candidates(
    content: str,
    raw_output: Any,
) -> tuple[ExtractedEntity, ...]:
    if raw_output is None or isinstance(raw_output, (str, bytes, Mapping)):
        raise EntityOutputError("entity extractor output malformed")
    try:
        candidates = list(raw_output)
    except Exception as exc:
        raise EntityOutputError(
            f"entity extractor output malformed ({type(exc).__name__})"
        ) from None

    seen: dict[tuple[str, int, int, str], ExtractedEntity] = {}
    for item in candidates:
        if not isinstance(item, Mapping):
            continue
        label = item.get("label")
        if not isinstance(label, str) or label not in GLINER_LABEL_TO_TYPE:
            continue
        canonical_type = GLINER_LABEL_TO_TYPE[label]
        start = item.get("start")
        end = item.get("end")
        raw_text = item.get("text")
        if (
            not isinstance(start, Integral)
            or isinstance(start, bool)
            or not isinstance(end, Integral)
            or isinstance(end, bool)
            or not isinstance(raw_text, str)
        ):
            continue
        start_offset = int(start)
        end_offset = int(end)
        if start_offset < 0 or end_offset > len(content) or end_offset <= start_offset:
            continue
        if content[start_offset:end_offset] != raw_text:
            continue
        entity = ExtractedEntity(
            type=canonical_type,
            raw_text=raw_text,
            normalized=normalize_entity(canonical_type, raw_text),
            start_offset=start_offset,
            end_offset=end_offset,
        )
        key = (canonical_type, start_offset, end_offset, raw_text)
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


class GlinerEntityExtractor:
    """Lazy pinned GLiNER ONNX CPU extractor with injectable fake for unit tests."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        extract_fn: Callable[[str, Sequence[str]], Any] | None = None,
        model_factory: Callable[..., Any] | None = None,
    ) -> None:
        if settings is None and extract_fn is None:
            raise EntityConfigurationError("settings or injected extract_fn are required")
        if settings is not None and (
            settings.gliner_model_id != GLINER_MODEL_ID
            or settings.gliner_model_revision != GLINER_MODEL_REVISION
        ):
            raise EntityConfigurationError(
                "configured GLiNER model id/revision does not match pinned model"
            )
        self._settings = settings
        self._extract_fn = extract_fn
        self._model_factory = model_factory
        self._load_lock = threading.RLock()
        self._extract_lock = threading.RLock()
        self._model: Any | None = None

    def _ensure_model(self) -> Any:
        if self._model is not None:
            return self._model
        with self._load_lock:
            if self._model is not None:
                return self._model
            if self._settings is None:
                raise EntityConfigurationError("real model settings are required")
            try:
                factory = self._model_factory
                if factory is None:
                    from fast_gliner import FastGLiNER

                    factory = FastGLiNER.from_pretrained
                # fast-gliner's from_pretrained forwards kwargs to snapshot_download
                # and exposes no ONNX thread option; extraction is serialized by
                # _extract_lock and thread usage is verified in integration tasks.
                model = factory(
                    model_id=self._settings.gliner_model_id,
                    onnx_path=GLINER_ONNX_FILE,
                    execution_provider="cpu",
                    revision=self._settings.gliner_model_revision,
                    cache_dir=str(self._settings.model_cache_dir),
                    allow_patterns=list(GLINER_ALLOW_PATTERNS),
                )
            except EntityExtractionError:
                raise
            except Exception as exc:
                raise EntityLoadError(
                    f"failed to load GLiNER model ({type(exc).__name__})"
                ) from None
            self._model = model
            return model

    def _run_extractor(self, content: str) -> Any:
        if self._extract_fn is not None:
            try:
                return self._extract_fn(content, list(GLINER_MODEL_LABELS))
            except EntityExtractionError:
                raise
            except Exception as exc:
                raise EntityExtractionError(
                    f"entity extraction failed ({type(exc).__name__})"
                ) from None
        model = self._ensure_model()
        try:
            return model.predict_entities(content, list(GLINER_MODEL_LABELS))
        except EntityExtractionError:
            raise
        except Exception as exc:
            raise EntityExtractionError(
                f"entity extraction failed ({type(exc).__name__})"
            ) from None

    def extract_entities(self, content: str) -> tuple[ExtractedEntity, ...]:
        """Extract fixed-schema entities from chunk content with deterministic offsets."""
        if not isinstance(content, str):
            raise EntityInputError("entity extraction content must be text")
        if not content.strip():
            return ()
        with self._extract_lock:
            raw_output = self._run_extractor(content)
            return _parse_candidates(content, raw_output)
