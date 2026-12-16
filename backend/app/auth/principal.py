"""API key hashing, AuthPrincipal interface, and RLS-compatible resolver."""

from __future__ import annotations

import hashlib
import hmac
import re
import uuid
from dataclasses import dataclass
from typing import Annotated, Any, Protocol

from fastapi import Depends, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session

SessionDep = Annotated[AsyncSession, Depends(get_session)]

BearerPattern = re.compile(r"^[\x21-\x7e]+$")
AUTH_LOOKUP_CONTEXT_SQL = text("SELECT set_config('app.lookup_key_hash', :lookup_hash, true)")
AUTH_TENANT_CONTEXT_SQL = text("SELECT set_config('app.tenant_id', :tenant_id, true)")
AUTH_KEY_SELECT_SQL = text(
    "SELECT id, tenant_id, key_prefix, revoked_at FROM public.api_keys WHERE key_hash = :key_hash"
)
AUTH_TOUCH_KEY_SQL = text(
    "UPDATE public.api_keys SET last_used_at = CURRENT_TIMESTAMP "
    "WHERE id = :key_id "
    "AND (last_used_at IS NULL OR last_used_at < CURRENT_TIMESTAMP - INTERVAL '1 minute')"
)


class AuthenticationError(Exception):
    """Equivalent to HTTP 401; message is safe for clients."""


@dataclass(frozen=True)
class AuthPrincipal:
    tenant_id: uuid.UUID
    key_id: uuid.UUID
    key_prefix: str


class PrincipalResolver(Protocol):
    async def resolve(self, authorization: str | None) -> AuthPrincipal: ...


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def api_key_prefix(raw_key: str) -> str:
    return raw_key[:8]


def verify_api_key(raw_key: str, expected_hash: str) -> bool:
    """Constant-time hash comparison for non-DB verification/CLI paths."""
    return hmac.compare_digest(hash_api_key(raw_key), expected_hash)


def extract_bearer_token(authorization: str | None) -> str:
    if not authorization or not isinstance(authorization, str):
        raise AuthenticationError("missing bearer token")
    parts = authorization.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise AuthenticationError("invalid authorization header")
    token = parts[1].strip()
    if not token or not BearerPattern.fullmatch(token):
        raise AuthenticationError("invalid bearer token")
    return token


async def select_key_row_by_hash(session: AsyncSession, key_hash: str) -> dict[str, Any] | None:
    """Execute the api_keys lookup; RLS reveals a row only with matching lookup context."""
    result = await session.execute(AUTH_KEY_SELECT_SQL, {"key_hash": key_hash})
    row = result.mappings().first()
    return dict(row) if row is not None else None


async def lookup_key_row_by_hash(session: AsyncSession, key_hash: str) -> dict[str, Any] | None:
    """Set transaction-local lookup hash then query api_keys under RLS."""
    await session.execute(AUTH_LOOKUP_CONTEXT_SQL, {"lookup_hash": key_hash})
    return await select_key_row_by_hash(session, key_hash)


class ApiKeyResolver:
    """API-key implementation of PrincipalResolver; JWT can replace it later."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def resolve(self, authorization: str | None) -> AuthPrincipal:
        token = extract_bearer_token(authorization)
        key_hash = hash_api_key(token)
        async with self._session.begin():
            row = await lookup_key_row_by_hash(self._session, key_hash)
            if row is None or row["revoked_at"] is not None:
                raise AuthenticationError("invalid or revoked API key")
            tenant_id = uuid.UUID(str(row["tenant_id"]))
            key_id = uuid.UUID(str(row["id"]))
            key_prefix = str(row["key_prefix"])
            await self._session.execute(AUTH_TENANT_CONTEXT_SQL, {"tenant_id": str(tenant_id)})
            await self._session.execute(AUTH_TOUCH_KEY_SQL, {"key_id": str(key_id)})
        return AuthPrincipal(tenant_id=tenant_id, key_id=key_id, key_prefix=key_prefix)


async def get_current_principal(request: Request, session: SessionDep) -> AuthPrincipal:
    resolver: PrincipalResolver = ApiKeyResolver(session)
    try:
        principal = await resolver.resolve(request.headers.get("authorization"))
    except AuthenticationError as exc:
        raise HTTPException(status_code=401, detail="missing or invalid API key") from exc
    request.state.tenant_id = str(principal.tenant_id)
    return principal
