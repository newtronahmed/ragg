"""Unit tests for API-key hashing, bearer parsing, and AuthPrincipal resolver."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest

from app.auth.principal import (
    ApiKeyResolver,
    AuthenticationError,
    AuthPrincipal,
    extract_bearer_token,
    hash_api_key,
    lookup_key_row_by_hash,
    select_key_row_by_hash,
    verify_api_key,
)

RAW_KEY = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90"
TENANT_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
KEY_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")


class FakeResult:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self._row = row

    def mappings(self) -> FakeResult:
        return self

    def first(self) -> dict[str, Any] | None:
        return self._row


class FakeTransaction:
    def __init__(self, session: FakeSession) -> None:
        self.session = session

    async def __aenter__(self) -> FakeTransaction:
        self.session.events.append("begin")
        return self

    async def __aexit__(self, *args: Any) -> None:
        self.session.events.append("rollback" if args[0] is not None else "commit")


class FakeSession:
    def __init__(self, api_key_row: dict[str, Any] | None = None) -> None:
        self.api_key_row = api_key_row
        self.lookup_hash: str | None = None
        self.tenant_id: str | None = None
        self.last_used_key_id: str | None = None
        self.events: list[str] = []

    def begin(self) -> FakeTransaction:
        return FakeTransaction(self)

    @asynccontextmanager
    async def _unused(self) -> AsyncIterator[None]:
        yield

    async def execute(self, statement: Any, params: dict[str, str] | None = None) -> FakeResult:
        query = str(statement)
        params = params or {}
        if "set_config('app.lookup_key_hash'" in query:
            self.lookup_hash = params["lookup_hash"]
            self.events.append("lookup_context")
            return FakeResult(None)
        if "set_config('app.tenant_id'" in query:
            self.tenant_id = params["tenant_id"]
            self.events.append("tenant_context")
            return FakeResult(None)
        if "FROM public.api_keys WHERE key_hash" in query:
            self.events.append("select")
            if (
                self.lookup_hash is not None
                and self.lookup_hash == params["key_hash"]
                and self.api_key_row is not None
                and self.api_key_row.get("key_hash") == params["key_hash"]
            ):
                return FakeResult(
                    {
                        "id": self.api_key_row["id"],
                        "tenant_id": self.api_key_row["tenant_id"],
                        "key_prefix": self.api_key_row["key_prefix"],
                        "revoked_at": self.api_key_row["revoked_at"],
                    }
                )
            return FakeResult(None)
        if "UPDATE public.api_keys SET last_used_at" in query:
            self.last_used_key_id = params["key_id"]
            self.events.append("touch")
            return FakeResult(None)
        raise AssertionError(f"unexpected statement: {query}")


def api_key_row(revoked: bool = False) -> dict[str, Any]:
    return {
        "id": KEY_ID,
        "tenant_id": TENANT_ID,
        "key_prefix": RAW_KEY[:8],
        "key_hash": hash_api_key(RAW_KEY),
        "revoked_at": datetime.now(UTC) if revoked else None,
    }


def test_hashing_prefix_and_constant_time_verify() -> None:
    digest = hash_api_key(RAW_KEY)
    assert len(digest) == 64
    assert digest == hash_api_key(RAW_KEY)
    assert digest != RAW_KEY
    assert RAW_KEY[:8] == "a1b2c3d4"
    assert digest[:8] != RAW_KEY[:8]
    assert verify_api_key(RAW_KEY, digest) is True
    assert verify_api_key(RAW_KEY + "x", digest) is False


@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "Basic abc",
        "Bearer",
        "Bearer ",
        "Bearer abc def",
        "Bearer bad\ntoken",
    ],
)
def test_extract_bearer_token_rejects_missing_or_malformed(header: str | None) -> None:
    with pytest.raises(AuthenticationError):
        extract_bearer_token(header)


def test_extract_bearer_token_case_insensitive_and_trims() -> None:
    assert extract_bearer_token(f"  bearer   {RAW_KEY}  ") == RAW_KEY


def test_lookup_context_unset_or_wrong_returns_no_row() -> None:
    session = FakeSession(api_key_row())
    assert asyncio.run(select_key_row_by_hash(session, hash_api_key(RAW_KEY))) is None  # type: ignore[arg-type]

    session.lookup_hash = hash_api_key("wrong-key")
    assert asyncio.run(select_key_row_by_hash(session, hash_api_key(RAW_KEY))) is None  # type: ignore[arg-type]

    session.lookup_hash = hash_api_key(RAW_KEY)
    row = asyncio.run(select_key_row_by_hash(session, hash_api_key(RAW_KEY)))  # type: ignore[arg-type]
    assert row is not None and row["tenant_id"] == TENANT_ID

    fresh = FakeSession(api_key_row())
    looked_up = asyncio.run(lookup_key_row_by_hash(fresh, hash_api_key(RAW_KEY)))  # type: ignore[arg-type]
    assert looked_up is not None
    assert fresh.lookup_hash == hash_api_key(RAW_KEY)


def test_resolver_returns_principal_and_sets_transaction_local_contexts() -> None:
    session = FakeSession(api_key_row())
    principal = asyncio.run(ApiKeyResolver(session).resolve(f"Bearer {RAW_KEY}"))  # type: ignore[arg-type]

    assert principal == AuthPrincipal(tenant_id=TENANT_ID, key_id=KEY_ID, key_prefix=RAW_KEY[:8])
    assert session.events == [
        "begin",
        "lookup_context",
        "select",
        "tenant_context",
        "touch",
        "commit",
    ]
    assert session.lookup_hash == hash_api_key(RAW_KEY)
    assert session.tenant_id == str(TENANT_ID)
    assert session.last_used_key_id == str(KEY_ID)


def test_resolver_rejects_wrong_key_revoked_key_and_malformed_header() -> None:
    wrong = FakeSession(api_key_row())
    with pytest.raises(AuthenticationError):
        asyncio.run(ApiKeyResolver(wrong).resolve("Bearer " + "b" * 64))  # type: ignore[arg-type]
    assert wrong.events == ["begin", "lookup_context", "select", "rollback"]

    revoked = FakeSession(api_key_row(revoked=True))
    with pytest.raises(AuthenticationError):
        asyncio.run(ApiKeyResolver(revoked).resolve(f"Bearer {RAW_KEY}"))  # type: ignore[arg-type]
    assert revoked.events == ["begin", "lookup_context", "select", "rollback"]

    malformed = FakeSession(api_key_row())
    with pytest.raises(AuthenticationError):
        asyncio.run(ApiKeyResolver(malformed).resolve("Token " + RAW_KEY))  # type: ignore[arg-type]
    assert malformed.events == []
