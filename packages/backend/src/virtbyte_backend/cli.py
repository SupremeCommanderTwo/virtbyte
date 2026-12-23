"""
The ``virtbyte-backend`` command line: serve, migrate, and administer identities, nodes and held tasks.
"""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Final
from uuid import UUID, uuid4

from virtbyte_backend.db import Database
from virtbyte_backend.domain.clock import utc_now
from virtbyte_backend.domain.freshness import FreshnessPolicy, NodeStatus
from virtbyte_backend.domain.identity_inputs import MembershipAssignment
from virtbyte_backend.domain.operation_context import AuditContext, OperationContext
from virtbyte_backend.domain.principals import LOCAL_OPERATOR
from virtbyte_backend.errors import IdentityError, NodeNotFoundError
from virtbyte_backend.migrations import upgrade
from virtbyte_backend.schemas.nodes import NodeRegisterRequest, ReplaceCertificateRequest
from virtbyte_backend.schemas.operations_ha import ApiTokenCreate
from virtbyte_backend.schemas.pagination import BackwardPageParams, ForwardPageParams
from virtbyte_backend.server import run
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.compute.operator_tasks import OperatorTaskCoordinator
from virtbyte_backend.services.identity import IdentityService
from virtbyte_backend.services.nodes import NodeService
from virtbyte_backend.services.operations_ha import AutomationService
from virtbyte_backend.settings import BackendSettings
from virtbyte_contracts import VirtbyteError

__all__ = ["main"]

CLI_ACTOR: Final[str] = "cli"


def main(argv: Sequence[str] | None = None) -> int:
    """
    Run one command and return the process exit status.

    :param argv: the arguments after the program name; ``sys.argv`` if omitted.
    """
    arguments = _parser().parse_args(argv)
    settings = BackendSettings()

    if arguments.command == "serve":
        run()
        return 0

    if arguments.command == "migrate":
        asyncio.run(upgrade(settings.database_url))
        return 0

    if arguments.command == "node":
        return asyncio.run(_node_command(settings, arguments))

    if arguments.command == "tasks":
        return asyncio.run(_tasks_command(settings, arguments))

    if arguments.command == "api-token":
        return asyncio.run(_token_command(settings, arguments))

    return asyncio.run(_identity_command(settings, arguments))


async def _identity_command(settings: BackendSettings, arguments: argparse.Namespace) -> int:
    """
    Run an ``identity`` subcommand against the database.

    :param settings: tells where the database is.
    :param arguments: the parsed command line.
    :return: the exit status.
    """
    database = Database(settings.database_url)
    try:
        async with database.transaction() as session:
            return await _dispatch(IdentityService(session), arguments)
    except IdentityError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    finally:
        await database.dispose()


async def _node_command(settings: BackendSettings, arguments: argparse.Namespace) -> int:
    """
    Run a ``node`` subcommand against the database.

    :param settings: tells where the database is.
    :param arguments: the parsed command line.
    :return: the exit status.
    """
    database = Database(settings.database_url)
    try:
        async with database.transaction() as session:
            return await _node_action(NodeService(session, _policy(settings), utc_now), arguments)
    except NodeNotFoundError as error:
        print(f"error: unknown node {error}", file=sys.stderr)
        return 1
    except VirtbyteError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    finally:
        await database.dispose()


async def _tasks_command(settings: BackendSettings, arguments: argparse.Namespace) -> int:
    """
    Run a held-task operator command against the database.

    :param settings: backend configuration.
    :param arguments: parsed command line.
    :return: exit status.
    """
    database = Database(settings.database_url)
    policy = _policy(settings)
    try:
        async with database.transaction() as session:
            service = OperatorTaskCoordinator(session, Admission(session, policy, utc_now), utc_now)
            return await _tasks_action(service, arguments)
    except VirtbyteError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    finally:
        await database.dispose()


async def _node_action(nodes: NodeService, arguments: argparse.Namespace) -> int:
    """
    Perform the chosen node action.

    :param nodes: the node service.
    :param arguments: the parsed command line.
    """
    if arguments.node_command == "list":
        page = await nodes.list_nodes(cluster_id=None, page=ForwardPageParams(limit=100))
        for node in page.items:
            state = "revoked" if node.status == NodeStatus.REVOKED else "active"
            print(f"{node.id}  {node.name}  {node.cluster_name}  v{node.configuration_version}  {state}")

        return 0

    if arguments.node_command == "register":
        cert_pem = arguments.cert.read_text(encoding="ascii") if arguments.cert else None
        registered = await nodes.register(
            NodeRegisterRequest.model_construct(
                cluster_id=arguments.cluster_id,
                name=arguments.name,
                agent_endpoint=arguments.endpoint,
                certificate_pem=cert_pem,
                certificate_sha256=arguments.pin,
            ),
            audit=AuditContext(CLI_ACTOR, "cli"),
        )
        print(f"{registered.id}  {registered.name}  registered")
        return 0

    if arguments.node_command == "replace-certificate":
        cert_pem = arguments.cert.read_text(encoding="ascii") if arguments.cert else None
        updated = await nodes.replace_certificate(
            arguments.node_id,
            ReplaceCertificateRequest.model_construct(
                expected_version=arguments.version, certificate_pem=cert_pem, certificate_sha256=arguments.pin
            ),
            audit=AuditContext(CLI_ACTOR, "cli"),
        )
        print(f"{updated.id}  v{updated.configuration_version}  certificate replaced")
        return 0

    await nodes.revoke(arguments.node_id, audit=AuditContext(CLI_ACTOR, "cli"))
    return 0


async def _tasks_action(compute: OperatorTaskCoordinator, arguments: argparse.Namespace) -> int:
    """
    List, retry or fail held durable tasks.

    :param compute: held task coordinator.
    :param arguments: parsed CLI options.
    """
    if arguments.tasks_command == "held":
        page = await compute.list_held_tasks(page=BackwardPageParams(limit=100))
        for task in page.items:
            print(f"{task.id}  vm={task.vm_id}  kind={task.kind.value}  attempts={task.attempts}  {task.last_error}")

        return 0

    if arguments.tasks_command == "retry":
        accepted = await compute.operator_retry_task(
            arguments.task_id,
            reason=arguments.reason,
            context=OperationContext(CLI_ACTOR, "cli", f"cli-{uuid4()}"),
            actor_user_id=None,
        )
        print(f"{accepted.task_id}  retried")
        return 0

    failed = await compute.fail_held_task(
        arguments.task_id, audit=AuditContext(CLI_ACTOR, "cli"), reason=arguments.reason, actor_user_id=None
    )
    print(f"{failed.id}  {failed.status.value}")
    return 0


def _policy(settings: BackendSettings) -> FreshnessPolicy:
    """
    Build the freshness policy from the settings.

    :param settings: the backend configuration.
    :return: The freshness policy from the settings.
    """
    return FreshnessPolicy(
        suspect_after=timedelta(seconds=settings.node_suspect_seconds),
        offline_after=timedelta(seconds=settings.node_offline_seconds),
    )


async def _dispatch(service: IdentityService, arguments: argparse.Namespace) -> int:
    """
    Perform the chosen identity action.

    :param service: the identity service.
    :param arguments: the parsed command line.
    """
    if arguments.identity_command == "users":
        for user in await service.list_users():
            flags = ("admin " if user.platform_admin else "") + ("disabled" if user.disabled else "")
            print(f"{user.id}  {user.display_name}  {flags}".rstrip())

        return 0

    if arguments.identity_command == "set-user":
        await service.set_user(
            arguments.user_id, platform_admin=arguments.admin, disabled=arguments.disabled, actor=CLI_ACTOR
        )
        return 0

    if arguments.role:
        role_id: UUID | None = await service.resolve_role_id(arguments.role)
        if role_id is None:
            raise SystemExit(f"unknown role: {arguments.role}")
    else:
        role_id = None

    await service.set_member(
        arguments.user_id,
        arguments.project_id,
        MembershipAssignment(role_id, scope=arguments.scope, permissions=arguments.permissions or ()),
        actor=CLI_ACTOR,
    )
    return 0


def _parser() -> argparse.ArgumentParser:
    """
    Build the argument parser.

    :return: The argument parser.
    """
    parser = argparse.ArgumentParser(prog="virtbyte-backend")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="serve the HTTP API")
    commands.add_parser("migrate", help="bring the database schema up to date")

    _add_identity_parser(commands)
    _add_node_parser(commands)
    _add_tasks_parser(commands)
    _add_token_parser(commands)
    return parser


async def _token_command(settings: BackendSettings, arguments: argparse.Namespace) -> int:
    """
    Create, list or revoke programmatic API tokens for CLI and Terraform automation.

    :param settings: backend configuration.
    :param arguments: parsed CLI options.
    """
    database = Database(settings.database_url)
    try:
        async with database.transaction() as session:
            auto = AutomationService(session, utc_now)
            if arguments.subaction == "list":
                for tok in await auto.list_tokens():
                    print(f"{tok.id}  {tok.token_prefix}  {tok.name}  revoked={tok.revoked}")

                return 0

            if arguments.subaction == "revoke":
                await auto.revoke_token(arguments.token_id, actor=CLI_ACTOR)
                return 0

            created = await auto.create_token(
                ApiTokenCreate(name=arguments.name, platform_admin=arguments.admin, expires_in_days=arguments.days),
                principal=LOCAL_OPERATOR,
            )
            print(created.plaintext_token)
            return 0
    except VirtbyteError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    finally:
        await database.dispose()


def _add_token_parser(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """
    Register ``api-token`` CLI subcommands.

    :param commands: root subparser collection.
    """
    token = commands.add_parser("api-token", help="manage programmatic Bearer API tokens")
    actions = token.add_subparsers(dest="subaction", required=True)
    actions.add_parser("list", help="list API tokens")

    create = actions.add_parser("create", help="create a new Bearer API token")
    create.add_argument("name")
    create.add_argument("--admin", action="store_true", default=True)
    create.add_argument("--days", type=int, default=None)

    revoke = actions.add_parser("revoke", help="revoke an existing API token")
    revoke.add_argument("token_id", type=UUID)


def _add_identity_parser(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """
    Register identity administration subcommands.

    :param commands: root subparser collection.
    """
    identity = commands.add_parser("identity", help="administer users and roles")
    actions = identity.add_subparsers(dest="identity_command", required=True)
    actions.add_parser("users", help="list users")

    set_user = actions.add_parser("set-user", help="change a user's authority")
    set_user.add_argument("user_id", type=UUID)
    set_user.add_argument("--admin", action="store_true", help="grant platform authority")
    set_user.add_argument("--disabled", action="store_true", help="block the user")

    set_member = actions.add_parser("set-member", help="set or remove a project role and direct permissions")
    set_member.add_argument("user_id", type=UUID)
    set_member.add_argument("project_id", type=UUID)

    set_member.add_argument("--role", help="custom role name or UUID (omit with no --permission to remove)")
    set_member.add_argument("--scope", choices=["all", "own"], default="all")
    set_member.add_argument("--permission", dest="permissions", action="append", help="direct permission key")


def _add_node_parser(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """
    Register node lifecycle subcommands.

    :param commands: root subparser collection.
    """
    node = commands.add_parser("node", help="administer nodes")
    node_actions = node.add_subparsers(dest="node_command", required=True)
    node_actions.add_parser("list", help="list nodes")

    register = node_actions.add_parser("register", help="register an existing node certificate")
    register.add_argument("cluster_id", type=UUID)
    register.add_argument("name")
    register.add_argument("endpoint")

    reg_auth = register.add_mutually_exclusive_group(required=True)
    reg_auth.add_argument("--cert", type=Path, help="path to leaf PEM certificate")
    reg_auth.add_argument("--pin", help="SHA-256 fingerprint (hex or sha256:<hex>)")

    replace = node_actions.add_parser("replace-certificate", help="rotate a node's pinned certificate")
    replace.add_argument("node_id", type=UUID)
    replace.add_argument("--version", type=int, required=True, help="current configuration version")

    rep_auth = replace.add_mutually_exclusive_group(required=True)
    rep_auth.add_argument("--cert", type=Path, help="path to new leaf PEM certificate")
    rep_auth.add_argument("--pin", help="new SHA-256 fingerprint (hex or sha256:<hex>)")

    revoke = node_actions.add_parser("revoke", help="stop trusting a node")
    revoke.add_argument("node_id", type=UUID)


def _add_tasks_parser(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """
    Register held-task operator subcommands.

    :param commands: root subparser collection.
    """
    tasks = commands.add_parser("tasks", help="operate on held durable tasks")
    task_actions = tasks.add_subparsers(dest="tasks_command", required=True)
    task_actions.add_parser("held", help="list tasks awaiting operator review")

    retry = task_actions.add_parser("retry", help="retry a held start or shutdown task")
    retry.add_argument("task_id", type=UUID)
    retry.add_argument("--reason", required=True)

    fail = task_actions.add_parser("fail", help="retire an unrecoverable held task as FAILED")
    fail.add_argument("task_id", type=UUID)
    fail.add_argument("--reason", required=True)
