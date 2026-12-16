"""Authenticated /me endpoint returning tenant/key metadata (never the key)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.auth.principal import AuthPrincipal, get_current_principal

router = APIRouter()
PrincipalDep = Annotated[AuthPrincipal, Depends(get_current_principal)]


class MeResponse(BaseModel):
    tenant_id: uuid.UUID
    key_id: uuid.UUID
    key_prefix: str


@router.get("/me", response_model=MeResponse)
async def me(principal: PrincipalDep) -> MeResponse:
    return MeResponse(
        tenant_id=principal.tenant_id,
        key_id=principal.key_id,
        key_prefix=principal.key_prefix,
    )
