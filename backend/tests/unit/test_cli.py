"""Unit tests for provisioning CLI argument parsing, guards, and safe output."""

from __future__ import annotations

import argparse
import asyncio
import uuid
from typing import Any

import pytest

from app.cli import (
    CliError,
    build_parser,
    execute_command,
    format_provision_output,
    main,
    validate_provisioner_role,
)
from app.services.invariants import Violation

TENANT = uuid.UUID("11111111-1111-1111-1111-111111111111")
KEY_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")


class FakeCliConnection:
    def __init__(
        self,
        role_row: dict[str, Any] | None = None,
        provision_row: dict[str, Any] | None = None,
    ) -> None:
        self.role_row = role_row or {
            "role_name": "rag_provisioner",
            "rolsuper": False,
            "rolbypassrls": False,
        }
        self.provision_row = provision_row
        self.queries: list[str] = []
        self.closed = False

    async def fetchrow(self, query: str, *args: Any) -> Any:
        self.queries.append(query)
        if "FROM pg_roles" in query:
            return self.role_row
        if "provision_tenant" in query:
            return self.provision_row
        if "deprovision_tenant" in query:
            return {"result": None}
        raise AssertionError(f"unexpected fetchrow: {query}")

    async def fetch(self, query: str, *args: Any) -> list[Any]:
        raise AssertionError(f"unexpected fetch: {query}")

    async def close(self) -> None:
        self.closed = True


def test_parse_args_valid_and_invalid_uuid() -> None:
    args = build_parser().parse_args(["provision", "--tenant-id", str(TENANT)])
    assert args.command == "provision"
    assert args.tenant_id == TENANT

    with pytest.raises(SystemExit):
        build_parser().parse_args(["provision", "--tenant-id", "not-a-uuid"])


def test_validate_provisioner_role_accepts_only_safe_role() -> None:
    validate_provisioner_role(
        {"role_name": "rag_provisioner", "rolsuper": False, "rolbypassrls": False}
    )
    for row in [
        None,
        {"role_name": "rag_app", "rolsuper": False, "rolbypassrls": False},
        {"role_name": "rag_provisioner", "rolsuper": True, "rolbypassrls": False},
        {"role_name": "rag_provisioner", "rolsuper": False, "rolbypassrls": True},
    ]:
        with pytest.raises(CliError):
            validate_provisioner_role(row)


def test_format_provision_output_prints_key_once_and_handles_noop() -> None:
    created = format_provision_output(
        {
            "tenant_id": TENANT,
            "key_id": KEY_ID,
            "key_prefix": "abcd1234",
            "plaintext_key": "secret-one-time-key",
            "created": True,
        }
    )
    assert "api_key=secret-one-time-key" in created
    assert created.count("secret-one-time-key") == 1

    noop = format_provision_output(
        {
            "tenant_id": TENANT,
            "key_id": KEY_ID,
            "key_prefix": "abcd1234",
            "plaintext_key": None,
            "created": False,
        }
    )
    assert "created=false" in noop
    assert "not shown" in noop


def test_provision_command_checks_role_and_prints_key(
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = argparse.Namespace(command="provision", tenant_id=TENANT)
    conn = FakeCliConnection(
        provision_row={
            "tenant_id": TENANT,
            "key_id": KEY_ID,
            "key_prefix": "abcd1234",
            "plaintext_key": "secret-one-time-key",
            "created": True,
        }
    )
    code = asyncio.run(execute_command(args, conn))  # type: ignore[arg-type]
    captured = capsys.readouterr()
    assert code == 0
    assert "api_key=secret-one-time-key" in captured.out
    assert captured.out.count("secret-one-time-key") == 1
    assert "secret-one-time-key" not in captured.err
    assert any("FROM pg_roles" in query for query in conn.queries)
    assert any("provision_tenant" in query for query in conn.queries)


def test_provision_refuses_wrong_role_before_calling_function(
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = argparse.Namespace(command="provision", tenant_id=TENANT)
    conn = FakeCliConnection(
        role_row={"role_name": "rag_app", "rolsuper": False, "rolbypassrls": False}
    )
    with pytest.raises(CliError):
        asyncio.run(execute_command(args, conn))  # type: ignore[arg-type]
    assert not any("provision_tenant" in query for query in conn.queries)
    assert "secret" not in capsys.readouterr().out


def test_deprovision_and_verify_commands(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = argparse.Namespace(command="deprovision", tenant_id=TENANT)
    conn = FakeCliConnection()
    code = asyncio.run(execute_command(args, conn))  # type: ignore[arg-type]
    captured = capsys.readouterr()
    assert code == 0
    assert f"deprovisioned tenant_id={TENANT}" in captured.out

    async def healthy_check(connection: Any) -> list[Violation]:
        return []

    async def failing_check(connection: Any) -> list[Violation]:
        return [Violation("partition_missing", "tenant has no partition")]

    verify_args = argparse.Namespace(command="verify-invariants")
    monkeypatch.setattr("app.cli.check_invariants", healthy_check)
    assert asyncio.run(execute_command(verify_args, conn)) == 0  # type: ignore[arg-type]
    assert "invariants: ok" in capsys.readouterr().out

    monkeypatch.setattr("app.cli.check_invariants", failing_check)
    assert asyncio.run(execute_command(verify_args, conn)) == 1  # type: ignore[arg-type]
    assert "violation: partition_missing" in capsys.readouterr().out


def test_main_requires_connection_and_help_works(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    assert "provision" in capsys.readouterr().out
