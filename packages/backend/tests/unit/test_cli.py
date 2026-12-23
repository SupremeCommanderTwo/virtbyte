"""
The identity administration commands.
"""

import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from virtbyte_backend.cli import main
from virtbyte_backend.db import Database
from virtbyte_backend.domain.identity_inputs import UserIdentityInput
from virtbyte_backend.domain.role_defaults import ROLE_VIEWER_ID
from virtbyte_backend.models import DEFAULT_CLUSTER_ID, DEFAULT_PROJECT_ID, IdentityEvent, ManagementAudit, Node
from virtbyte_backend.services.identity import IdentityService


@pytest.fixture
def cli_database(database_url: str, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("VIRTBYTE_DATABASE_URL", database_url)
    return database_url


async def register_user(database_url: str) -> UUID:
    database = Database(database_url)
    try:
        async with database.transaction() as session:
            return await IdentityService(session).open_session(
                UserIdentityInput(issuer="i", subject="s", display_name="Sam"),
                token="t",
                expires_at=datetime(2999, 1, 1, tzinfo=UTC),
            )
    finally:
        await database.dispose()


async def audit_actions(database_url: str) -> list[tuple[str, str]]:
    database = Database(database_url)
    try:
        async with database.transaction() as session:
            events = (await session.scalars(select(IdentityEvent))).all()
        return sorted((event.actor, event.action) for event in events)
    finally:
        await database.dispose()


async def test_set_user_and_set_member_change_authority_and_are_audited(
    cli_database: str, capsys: pytest.CaptureFixture[str]
) -> None:
    user = await register_user(cli_database)

    assert await asyncio.to_thread(main, ["identity", "set-user", str(user), "--admin"]) == 0
    assert (
        await asyncio.to_thread(
            main,
            [
                "identity",
                "set-member",
                str(user),
                str(DEFAULT_PROJECT_ID),
                "--role",
                "Viewer",
                "--permission",
                "vm.view",
            ],
        )
        == 0
    )
    assert await asyncio.to_thread(main, ["identity", "users"]) == 0

    assert "Sam  admin" in capsys.readouterr().out
    assert await audit_actions(cli_database) == [("cli", f"member.set:{ROLE_VIEWER_ID}"), ("cli", "user.promote")]


@pytest.mark.usefixtures("cli_database")
async def test_an_unknown_user_is_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    status = await asyncio.to_thread(main, ["identity", "set-user", str(uuid4())])

    assert status == 1
    assert "unknown user" in capsys.readouterr().err


@pytest.mark.usefixtures("cli_database")
async def test_migrate_is_idempotent() -> None:
    assert await asyncio.to_thread(main, ["migrate"]) == 0


async def test_nodes_are_listed_and_revoked(cli_database: str, capsys: pytest.CaptureFixture[str]) -> None:
    node_id = await add_node(cli_database)

    assert await asyncio.to_thread(main, ["node", "list"]) == 0
    assert "active" in capsys.readouterr().out
    assert await asyncio.to_thread(main, ["node", "revoke", str(node_id)]) == 0
    assert await asyncio.to_thread(main, ["node", "list"]) == 0

    assert "revoked" in capsys.readouterr().out
    assert ("cli", "node.revoke") in await audit_actions_of_nodes(cli_database)


@pytest.mark.usefixtures("cli_database")
async def test_revoking_an_unknown_node_is_an_error(capsys: pytest.CaptureFixture[str]) -> None:
    status = await asyncio.to_thread(main, ["node", "revoke", str(uuid4())])

    assert status == 1
    assert "unknown node" in capsys.readouterr().err


async def add_node(database_url: str) -> UUID:
    database = Database(database_url)
    node = Node(
        cluster_id=DEFAULT_CLUSTER_ID, name="n", endpoint="https://127.0.0.1:8443", certificate_sha256=b"x" * 32
    )
    try:
        async with database.transaction() as session:
            session.add(node)
        return node.id
    finally:
        await database.dispose()


async def audit_actions_of_nodes(database_url: str) -> list[tuple[str, str]]:
    database = Database(database_url)
    try:
        async with database.transaction() as session:
            events = (await session.scalars(select(ManagementAudit))).all()
        return [(event.actor, event.action) for event in events]
    finally:
        await database.dispose()


async def test_cli_node_register_tasks_and_api_token_paths(
    cli_database: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_database
    # api-token create / list / revoke + error
    assert await asyncio.to_thread(main, ["api-token", "create", "ci-tok", "--days", "30"]) == 0
    assert await asyncio.to_thread(main, ["api-token", "list"]) == 0
    out_lines = capsys.readouterr().out.splitlines()
    assert any("ci-tok" in line for line in out_lines)
    tok_id = next(line.split()[0] for line in out_lines if "ci-tok" in line)
    assert await asyncio.to_thread(main, ["api-token", "revoke", tok_id]) == 0
    assert await asyncio.to_thread(main, ["api-token", "revoke", str(uuid4())]) == 1

    # node register / replace-certificate
    pin1 = "a" * 64
    pin2 = "b" * 64
    assert (
        await asyncio.to_thread(
            main, ["node", "register", str(DEFAULT_CLUSTER_ID), "cli-n", "https://10.9.0.1:8443", "--pin", pin1]
        )
        == 0
    )
    reg_line = capsys.readouterr().out.strip().splitlines()[-1]
    reg_node_id = reg_line.split()[0]
    assert (
        await asyncio.to_thread(main, ["node", "replace-certificate", reg_node_id, "--version", "0", "--pin", pin2])
        == 0
    )

    # tasks held + unknown retry/fail error
    assert await asyncio.to_thread(main, ["tasks", "held"]) == 0
    assert await asyncio.to_thread(main, ["tasks", "retry", str(uuid4()), "--reason", "check"]) == 1
    assert await asyncio.to_thread(main, ["tasks", "fail", str(uuid4()), "--reason", "check"]) == 1
