"""Provisioning and invariant verification admin CLI."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

import asyncpg
from dotenv import load_dotenv

from app.services.invariants import Violation, check_invariants

ROOT_DIR = Path(__file__).resolve().parents[2]
load_dotenv(ROOT_DIR / ".env", override=False)

ROLE_INFO_SQL = (
    "SELECT current_user AS role_name, r.rolsuper, r.rolbypassrls "
    "FROM pg_roles r WHERE r.rolname = current_user"
)
PROVISION_SQL = (
    "SELECT tenant_id, key_id, key_prefix, plaintext_key, created FROM public.provision_tenant($1)"
)
DEPROVISION_SQL = "SELECT public.deprovision_tenant($1) AS result"


class CliError(Exception):
    """A safe, user-facing CLI error that must not include secrets."""


class CliConnection(Protocol):
    async def fetchrow(self, query: str, *args: Any) -> Any: ...

    async def fetch(self, query: str, *args: Any) -> Sequence[Any]: ...

    async def close(self) -> None: ...


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="Hybrid RAG tenant provisioning and invariant administration",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    provision = sub.add_parser("provision", help="provision a tenant and mint first API key")
    provision.add_argument("--tenant-id", required=True, type=uuid.UUID)

    deprovision = sub.add_parser("deprovision", help="drop tenant partition and revoke keys")
    deprovision.add_argument("--tenant-id", required=True, type=uuid.UUID)

    sub.add_parser("verify-invariants", help="verify role, RLS, and partition invariants")
    return parser


def provisioner_dsn() -> str:
    override = os.getenv("PROVISIONER_DATABASE_URL")
    if override:
        return override
    required = ("RAG_PROVISIONER_DB_USER", "RAG_PROVISIONER_DB_PASSWORD", "POSTGRES_DB")
    missing = [name for name in required if not os.getenv(name)]
    if missing:
        raise CliError(f"missing required environment variables: {', '.join(missing)}")
    user = quote(os.environ["RAG_PROVISIONER_DB_USER"], safe="")
    password = quote(os.environ["RAG_PROVISIONER_DB_PASSWORD"], safe="")
    host = os.getenv("POSTGRES_HOST", "127.0.0.1")
    port = os.getenv("POSTGRES_PORT", "55432")
    database = os.environ["POSTGRES_DB"]
    return f"postgresql://{user}:{password}@{host}:{port}/{database}"


async def open_provisioner_connection() -> CliConnection:
    connection = await asyncpg.connect(provisioner_dsn())
    return connection


def validate_provisioner_role(row: Any) -> None:
    if row is None:
        raise CliError("could not determine the current database role")
    role_name = row["role_name"]
    if role_name != "rag_provisioner" or bool(row["rolsuper"]) or bool(row["rolbypassrls"]):
        raise CliError(
            "provision/deprovision requires non-superuser rag_provisioner role without BYPASSRLS"
        )


def format_provision_output(row: Any) -> str:
    created = bool(row["created"])
    lines = [
        f"tenant_id={row['tenant_id']}",
        f"key_id={row['key_id']}",
        f"key_prefix={row['key_prefix']}",
        f"created={'true' if created else 'false'}",
    ]
    if created:
        plaintext_key = row["plaintext_key"]
        if not plaintext_key:
            raise CliError("provisioning succeeded but no plaintext key was returned")
        lines.append(f"api_key={plaintext_key}")
    else:
        lines.append("api_key=(not shown; existing active key plaintext is not recoverable)")
    return "\n".join(lines)


async def execute_command(args: argparse.Namespace, connection: CliConnection) -> int:
    if args.command in {"provision", "deprovision"}:
        role_row = await connection.fetchrow(ROLE_INFO_SQL)
        validate_provisioner_role(role_row)

    if args.command == "provision":
        row = await connection.fetchrow(PROVISION_SQL, args.tenant_id)
        if row is None:
            raise CliError("provisioning returned no result")
        print(format_provision_output(row))
        return 0

    if args.command == "deprovision":
        await connection.fetchrow(DEPROVISION_SQL, args.tenant_id)
        print(f"deprovisioned tenant_id={args.tenant_id}")
        return 0

    violations: list[Violation] = await check_invariants(connection)
    if violations:
        for violation in violations:
            print(f"violation: {violation.code}: {violation.message}")
        return 1
    print("invariants: ok")
    return 0


async def _run(args: argparse.Namespace) -> int:
    connection = await open_provisioner_connection()
    try:
        return await execute_command(args, connection)
    finally:
        await connection.close()


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(_run(args))
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # never echo DSNs or raw driver details
        print(f"error: command failed ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
