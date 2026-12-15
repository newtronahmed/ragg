"""Unit tests for structured log redaction."""

import json
import logging

from app.observability.logging import REDACTED, SafeJsonFormatter, redact_sensitive


def test_redact_sensitive_removes_sensitive_fields_recursively() -> None:
    payload = {
        "tenant_id": "tenant-a",
        "authorization": "Bearer secret-key",
        "headers": {"cookie": "session=abc", "x-request-id": "req-1"},
        "document_content": "confidential document text",
        "answer": "generated answer",
        "query_text": "sensitive legal query",
        "nested": [{"api_key": "raw-key", "safe": "kept"}],
        "tags": {"Bearer set-secret-token"},
    }

    redacted = redact_sensitive(payload)

    assert redacted["tenant_id"] == "tenant-a"
    assert redacted["authorization"] == REDACTED
    assert redacted["headers"]["cookie"] == REDACTED
    assert redacted["headers"]["x-request-id"] == "req-1"
    assert redacted["document_content"] == REDACTED
    assert redacted["answer"] == REDACTED
    assert redacted["query_text"] == REDACTED
    assert redacted["nested"][0]["api_key"] == REDACTED
    assert redacted["nested"][0]["safe"] == "kept"
    assert redacted["tags"] == [f"Bearer {REDACTED}"]


def test_safe_json_formatter_redacts_extra_fields() -> None:
    record = logging.LogRecord(
        name="api",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="request completed",
        args=(),
        exc_info=None,
    )
    record.__dict__["tenant_id"] = "tenant-a"
    record.__dict__["api_key"] = "should-not-appear"
    record.__dict__["document_content"] = "should-not-appear either"
    record.__dict__["status"] = 200
    record.__dict__["X-API-Key"] = "header-secret"

    rendered = SafeJsonFormatter().format(record)
    parsed = json.loads(rendered)

    assert parsed["message"] == "request completed"
    assert parsed["level"] == "INFO"
    assert parsed["extra"]["tenant_id"] == "tenant-a"
    assert parsed["extra"]["status"] == 200
    assert "should-not-appear" not in rendered
    assert "should-not-appear either" not in rendered
    assert "header-secret" not in rendered


def test_safe_json_formatter_redacts_message_and_exception_channels() -> None:
    try:
        raise RuntimeError("api_key=secret-from-exception token=another-secret")
    except RuntimeError:
        import sys

        exc_info = sys.exc_info()

    record = logging.LogRecord(
        name="api",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="upstream failed: Authorization: Bearer secret-bearer-token password=hunter2",
        args=(),
        exc_info=exc_info,
    )

    rendered = SafeJsonFormatter().format(record)
    parsed = json.loads(rendered)

    assert "secret-bearer-token" not in rendered
    assert "hunter2" not in rendered
    assert "secret-from-exception" not in rendered
    assert "another-secret" not in rendered
    assert REDACTED in parsed["message"]
    assert REDACTED in parsed["exception"]
