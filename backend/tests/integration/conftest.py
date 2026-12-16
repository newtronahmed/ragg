"""Integration test fixtures for the isolated pinned integration stack."""

from __future__ import annotations

import os
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import asyncpg
import pytest

from app.core.config import Settings

RoleConnector = Callable[[str], Awaitable[asyncpg.Connection]]
TenantFactory = Callable[[], Awaitable[tuple[uuid.UUID, asyncpg.Record]]]


@dataclass(frozen=True)
class IntegrationConfig:
    settings: Settings
    host: str
    port: int
    database: str

    def dsn(self, role: str) -> str:
        credentials = {
            "admin": ("POSTGRES_ADMIN_USER", "POSTGRES_ADMIN_PASSWORD"),
            "app": ("RAG_APP_DB_USER", "RAG_APP_DB_PASSWORD"),
            "migrator": ("RAG_MIGRATOR_DB_USER", "RAG_MIGRATOR_DB_PASSWORD"),
            "provisioner": ("RAG_PROVISIONER_DB_USER", "RAG_PROVISIONER_DB_PASSWORD"),
        }
        user_key, password_key = credentials[role]
        user = quote(os.environ[user_key], safe="")
        password = quote(os.environ[password_key], safe="")
        return f"postgresql://{user}:{password}@{self.host}:{self.port}/{self.database}"


@pytest.fixture(scope="session")
def config() -> IntegrationConfig:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    return IntegrationConfig(
        settings=settings,
        host=os.getenv("POSTGRES_HOST", "127.0.0.1"),
        port=int(os.getenv("POSTGRES_PORT", "55432")),
        database=os.environ["POSTGRES_DB"],
    )


@pytest.fixture
async def connect(config: IntegrationConfig) -> Any:
    opened: list[asyncpg.Connection] = []

    async def _connect(role: str) -> asyncpg.Connection:
        connection = await asyncpg.connect(config.dsn(role))
        opened.append(connection)
        return connection

    yield _connect
    for connection in opened:
        if not connection.is_closed():
            await connection.close()


@pytest.fixture
async def tenant_factory(connect: RoleConnector) -> Any:
    created: list[uuid.UUID] = []

    async def _make() -> tuple[uuid.UUID, asyncpg.Record]:
        tenant_id = uuid.uuid4()
        provisioner = await connect("provisioner")
        row = await provisioner.fetchrow(
            "SELECT tenant_id, key_id, key_prefix, plaintext_key, created "
            "FROM public.provision_tenant($1::uuid)",
            tenant_id,
        )
        created.append(tenant_id)
        return tenant_id, row

    yield _make

    cleanup = await connect("provisioner")
    for tenant_id in created:
        try:
            await cleanup.fetchrow("SELECT public.deprovision_tenant($1::uuid)", tenant_id)
        except Exception as exc:  # cleanup must not mask test failure
            import sys

            print(
                f"integration cleanup warning: deprovision {tenant_id} failed: "
                f"{type(exc).__name__}",
                file=sys.stderr,
            )


def partition_name(tenant_id: uuid.UUID) -> str:
    return f"document_chunks_tenant_{tenant_id.hex}"
