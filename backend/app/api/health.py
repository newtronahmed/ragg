"""Health endpoint wired to database invariant checks."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.services.invariants import Violation, check_invariants

router = APIRouter()
SessionDep = Annotated[AsyncSession, Depends(get_session)]


class SessionInvariantConnection:
    """Adapt SQLAlchemy AsyncSession to the invariant checker's fetch protocol."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def fetchrow(self, query: str, *args: Any) -> dict[str, Any] | None:
        if args:
            raise ValueError("parameterized invariant queries are not supported")
        result = await self._session.execute(text(query))
        row = result.mappings().first()
        return dict(row) if row is not None else None

    async def fetch(self, query: str, *args: Any) -> list[dict[str, Any]]:
        if args:
            raise ValueError("parameterized invariant queries are not supported")
        result = await self._session.execute(text(query))
        return [dict(row) for row in result.mappings().all()]


@router.get("/health")
async def health(session: SessionDep) -> JSONResponse:
    violations: list[Violation] = await check_invariants(SessionInvariantConnection(session))
    if violations:
        return JSONResponse(
            status_code=503,
            content={
                "status": "unhealthy",
                "violations": [{"code": violation.code} for violation in violations],
            },
        )
    return JSONResponse(status_code=200, content={"status": "ok"})
