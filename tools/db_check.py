#!/usr/bin/env python3
"""
Run backend E2E and API route suites against PostgreSQL.

Reads ``VIRTBYTE_TEST_DATABASE_URL`` if set, otherwise reads ``.local/docker/compose.env``
(matching the local Docker stack). Each test creates and drops its own database.
"""

import os
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Final

__all__ = ["database_url_from_env", "main"]

ROOT = Path(__file__).resolve().parent.parent
SUITES: Final[tuple[str, ...]] = (
    "packages/backend/tests/e2e",
    "packages/backend/tests/unit/routes",
)


def database_url_from_env(env_file: Path) -> str:
    """
    Build a PostgreSQL connection URL from ``.local/docker/compose.env`` without printing secrets.

    :param env_file: path to the local compose environment file.
    :raises RuntimeError: if the port or password is missing or invalid.
    :return: A PostgreSQL connection URL from ``.local/docker/compose.env`` without printing secrets.
    """
    values = dict(
        line.split("=", 1)
        for line in env_file.read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.startswith("#")
    )
    port = int(values["POSTGRES_PORT"])
    if not 1 <= port <= 65535:
        raise RuntimeError("invalid POSTGRES_PORT in compose.env")

    password = urllib.parse.quote(values["POSTGRES_PASSWORD"], safe="")
    return f"postgresql+asyncpg://virtbyte:{password}@127.0.0.1:{port}/virtbyte"


def main() -> None:
    """
    Run the backend PostgreSQL E2E and route test suites.
    """
    env = os.environ.copy()
    if not env.get("VIRTBYTE_TEST_DATABASE_URL"):
        compose_env = ROOT / ".local/docker/compose.env"
        if compose_env.is_file():
            env["VIRTBYTE_TEST_DATABASE_URL"] = database_url_from_env(compose_env)

    command = [sys.executable, "-m", "pytest", *SUITES, "-v"]
    subprocess.run(command, cwd=ROOT, env=env, check=True)  # noqa: S603


if __name__ == "__main__":
    main()
