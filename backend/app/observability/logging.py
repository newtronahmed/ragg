"""Structured logging with sensitive-field redaction.

Pattern-based message/exception redaction is best-effort defense in depth;
sensitive values should still travel through extras with sensitive field names
(which are dropped unconditionally) rather than interpolated into messages.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

SENSITIVE_FIELD_NAMES = frozenset(
    {
        "answer",
        "answer_text",
        "authorization",
        "api_key",
        "apikey",
        "content",
        "cookie",
        "cookies",
        "document_content",
        "document_excerpt",
        "password",
        "query",
        "query_text",
        "secret",
        "token",
    }
)

REDACTED = "[REDACTED]"
_SENSITIVE_KEY_FRAGMENTS = (
    "authorization",
    "api_key",
    "apikey",
    "cookie",
    "password",
    "secret",
    "document_content",
    "answer_text",
    "query_text",
)
_SENSITIVE_KEY_VALUE_RE = re.compile(
    r"""(?ix)
    (["']?(?:authorization|proxy[_-]authorization|api[_-]?key|apikey|cookie|password|secret|token|document_content|answer_text|query_text)["']?\s*[:=]\s*)
    (?:"[^"]*"|'[^']*'|[^\s,;]+)
    """
)
_BEARER_TOKEN_RE = re.compile(r"(?i)(bearer\s+)[^\s,;]+")


def _is_sensitive_key(key: str) -> bool:
    lowered = key.strip().lower().replace("-", "_")
    if lowered in SENSITIVE_FIELD_NAMES:
        return True
    if any(fragment in lowered for fragment in _SENSITIVE_KEY_FRAGMENTS):
        return True
    return lowered == "token" or lowered.endswith("_token")


def redact_text(text: str) -> str:
    """Redact common sensitive tokens/patterns in message or exception text."""
    redacted = _BEARER_TOKEN_RE.sub(rf"\1{REDACTED}", text)
    return _SENSITIVE_KEY_VALUE_RE.sub(rf"\1{REDACTED}", redacted)


def redact_sensitive(value: Any) -> Any:
    """Recursively replace sensitive mapping values with a redaction marker."""
    if isinstance(value, Mapping):
        return {
            key: REDACTED if _is_sensitive_key(str(key)) else redact_sensitive(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_sensitive(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_sensitive(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return [redact_sensitive(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


class SafeJsonFormatter(logging.Formatter):
    """JSON log formatter that strips sensitive fields from structured extras."""

    def format(self, record: logging.LogRecord) -> str:
        standard = {
            "args",
            "asctime",
            "created",
            "exc_info",
            "exc_text",
            "filename",
            "funcName",
            "levelname",
            "levelno",
            "lineno",
            "module",
            "msecs",
            "message",
            "msg",
            "name",
            "pathname",
            "process",
            "processName",
            "relativeCreated",
            "stack_info",
            "thread",
            "threadName",
            "taskName",
        }
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_text(record.getMessage()),
        }
        extras = {
            key: value
            for key, value in record.__dict__.items()
            if key not in standard and not key.startswith("_")
        }
        if extras:
            payload["extra"] = redact_sensitive(extras)
        if record.exc_info:
            payload["exception"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str, sort_keys=True)
