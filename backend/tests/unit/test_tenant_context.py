"""Unit tests for transaction-local tenant context dependency."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.core.db import TENANT_CONTEXT_SQL, tenant_transaction


class FakeTransaction:
    def __init__(self, session: FakeSession) -> None:
        self.session = session

    async def __aenter__(self) -> FakeTransaction:
        self.session.events.append("begin")
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.session.events.append("rollback" if exc_type is not None else "commit")


class FakeSession:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.executed: list[tuple[str, dict[str, str]]] = []

    def begin(self) -> FakeTransaction:
        return FakeTransaction(self)

    async def execute(self, statement: object, params: dict[str, str]) -> None:
        self.events.append("execute")
        self.executed.append((str(statement), params))


@pytest.mark.asyncio
async def test_tenant_transaction_sets_context_inside_transaction() -> None:
    session = FakeSession()
    tenant_id = uuid.UUID("11111111-1111-1111-1111-111111111111")

    async with tenant_transaction(session, tenant_id) as yielded:  # type: ignore[arg-type]
        assert yielded is session

    assert session.events == ["begin", "execute", "commit"]
    assert len(session.executed) == 1
    statement, params = session.executed[0]
    assert statement == str(TENANT_CONTEXT_SQL)
    assert "set_config('app.tenant_id', :tenant_id, true)" in statement
    assert params == {"tenant_id": str(tenant_id)}


@pytest.mark.asyncio
async def test_tenant_transaction_rolls_back_on_exception() -> None:
    session = FakeSession()
    tenant_id = uuid.UUID("11111111-1111-1111-1111-111111111111")

    with pytest.raises(RuntimeError, match="boom"):
        async with tenant_transaction(session, tenant_id):  # type: ignore[arg-type]
            raise RuntimeError("boom")

    assert session.events == ["begin", "execute", "rollback"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tenant_id", [None, "", "   ", "not-a-uuid"])
async def test_tenant_transaction_rejects_missing_or_invalid_tenant(
    tenant_id: str | None,
) -> None:
    session = FakeSession()

    with pytest.raises(ValueError):
        async with tenant_transaction(session, tenant_id):  # type: ignore[arg-type]
            pass

    assert session.events == []
