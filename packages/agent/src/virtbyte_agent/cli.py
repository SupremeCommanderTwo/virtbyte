"""
Command-line entry point of the agent: ``serve`` (default) and ``enroll``.
"""

import argparse
import getpass
import sys
from collections.abc import Sequence
from pathlib import Path

from virtbyte_agent.server import run
from virtbyte_agent.services.enrollment import enroll, renew
from virtbyte_contracts import VirtbyteError

__all__ = ["main"]

DEFAULT_STATE_DIR = Path(".local/agent")


def main(argv: Sequence[str] | None = None) -> int:
    """
    Run a command and return the process exit status.

    :param argv: the arguments after the program name; ``sys.argv`` if omitted.
    """
    arguments = _parser().parse_args(argv)
    if arguments.command == "enroll":
        return _enroll(arguments)
    if arguments.command == "renew":
        return _renew(arguments)
    run()
    return 0


def _enroll(arguments: argparse.Namespace) -> int:
    """
    Redeem an invitation, asking for the token without echoing it.

    :param arguments: the parsed command line.
    :return: the exit status.
    """
    token = getpass.getpass("Invitation token: ") if sys.stdin.isatty() else sys.stdin.readline().strip()
    try:
        outcome = enroll(
            endpoint=arguments.endpoint, pin=arguments.server_pin, state_dir=arguments.state_dir, token=token
        )
    except VirtbyteError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    print(f"Enrolled as node {outcome.node_id}.")
    print(f"Start the agent with VIRTBYTE_AGENT_STATE_DIR={arguments.state_dir}")
    return 0


def _renew(arguments: argparse.Namespace) -> int:
    """
    Renew an enrolled agent's leaf certificate in place.

    :param arguments: parsed command-line arguments.
    :return: exit status.
    """
    try:
        outcome = renew(
            endpoint=arguments.endpoint,
            pin=arguments.server_pin,
            state_dir=arguments.state_dir,
            rotate_key=arguments.rotate_key,
        )
    except VirtbyteError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    print(f"Renewed certificate for node {outcome.node_id}.")
    return 0


def _parser() -> argparse.ArgumentParser:
    """
    Build the argument parser.

    :return: The argument parser.
    """
    parser = argparse.ArgumentParser(prog="virtbyte-agent")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve", help="serve the agent API (the default)")

    enrolling = commands.add_parser("enroll", help="redeem an invitation")
    enrolling.add_argument("--endpoint", required=True, help="enrollment URL")
    enrolling.add_argument("--server-pin", required=True, help="sha256:<hex>")
    enrolling.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)

    renewing = commands.add_parser("renew", help="renew the agent leaf certificate")
    renewing.add_argument("--endpoint", required=True, help="bootstrap URL")
    renewing.add_argument("--server-pin", required=True, help="sha256:<hex>")
    renewing.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)

    renewing.add_argument("--rotate-key", action="store_true", help="generate a fresh P-256 keypair")
    return parser
