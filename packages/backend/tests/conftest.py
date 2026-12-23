"""
Fixtures: a throwaway PostgreSQL server and one migrated database per test.
"""

import asyncio
import subprocess
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import asyncpg
import dev_pki
import pytest
from harness import Backend, LocalBackend, local_settings, oidc_settings, running_backend, running_local_backend
from provision_support import Cloud, build_cloud

from virtbyte_backend.migrations import upgrade
from virtbyte_backend.settings import BackendSettings

TEMPLATE_DATABASE = "virtbyte_template"
SERVER_START_TIMEOUT_SECONDS = 60


class PostgresServer:
    """
    A PostgreSQL server that listens on a unix socket in a temporary directory.
    """

    def __init__(self, socket_directory: Path) -> None:
        self.socket_directory = socket_directory

    def url(self, database: str) -> str:
        """
        Return the SQLAlchemy URL of ``database`` on this server.

        :param database: the database name.
        """
        return f"postgresql+asyncpg://postgres@/{database}?host={self.socket_directory}"

    async def administrate(self, statement: str) -> None:
        """
        Run one statement on the maintenance database.

        :param statement: the SQL to run, such as ``CREATE DATABASE``.
        """
        connection = await asyncpg.connect(host=str(self.socket_directory), user="postgres", database="postgres")
        try:
            await connection.execute(statement)
        finally:
            await connection.close()


@pytest.fixture(scope="session")
def postgres_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[PostgresServer]:
    """
    Start PostgreSQL once and create a migrated template database.
    """
    root = tmp_path_factory.mktemp("postgres")
    data, sockets = root / "data", root / "sockets"
    sockets.mkdir()
    subprocess.run(
        ["initdb", "-D", str(data), "-U", "postgres", "--auth=trust", "-E", "UTF8"], check=True, capture_output=True
    )
    options = f"-c listen_addresses= -c unix_socket_directories={sockets} -c fsync=off"
    subprocess.run(
        [*("pg_ctl", "-D", str(data), "-l", str(root / "server.log")), *("-o", options, "-w", "-s", "start")],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=SERVER_START_TIMEOUT_SECONDS,
    )
    server = PostgresServer(sockets)
    asyncio.run(server.administrate(f"CREATE DATABASE {TEMPLATE_DATABASE}"))
    asyncio.run(upgrade(server.url(TEMPLATE_DATABASE)))

    yield server

    subprocess.run(["pg_ctl", "-D", str(data), "-m", "immediate", "-w", "-s", "stop"], check=False)


@pytest.fixture
async def database_url(postgres_server: PostgresServer) -> AsyncIterator[str]:
    """
    Create a migrated database for one test and drop it afterwards.
    """
    name = f"test_{uuid.uuid4().hex}"
    await postgres_server.administrate(f"CREATE DATABASE {name} TEMPLATE {TEMPLATE_DATABASE}")

    yield postgres_server.url(name)

    await postgres_server.administrate(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture
async def backend(database_url: str) -> AsyncIterator[Backend]:
    """
    A running OIDC-mode backend over a fresh migrated database.
    """
    async with running_backend(oidc_settings(database_url)) as running:
        yield running


@pytest.fixture
def pki(tmp_path: Path) -> Path:
    """
    A fresh development PKI: root, issuer, enrollment, agent and backend.
    """
    directory = tmp_path / "pki"
    dev_pki.generate(directory)
    return directory


@pytest.fixture
def enrollment_settings(database_url: str, pki: Path) -> BackendSettings:
    """
    Local-mode settings with enrollment and polling configured against ``pki``.
    """
    return local_settings(
        database_url,
        node_issuer_cert=pki / "issuer.crt",
        node_issuer_key=pki / "issuer.key",
        agent_client_ca=pki / "ca.crt",
        enrollment_cert=pki / "enrollment.crt",
        enrollment_key=pki / "enrollment.key",
        node_ca=pki / "ca.crt",
        agent_client_cert=pki / "backend.crt",
        agent_client_key=pki / "backend.key",
    )


@pytest.fixture
async def local(enrollment_settings: BackendSettings) -> AsyncIterator[LocalBackend]:
    """
    A running local-mode backend with enrollment configured.
    """
    async with running_local_backend(enrollment_settings) as running:
        yield running


@pytest.fixture
async def imaged(database_url: str, tmp_path: Path) -> AsyncIterator[LocalBackend]:
    """
    A local-mode backend whose image directory is under ``tmp_path``.
    """
    settings = local_settings(database_url, image_dir=tmp_path / "images")
    async with running_local_backend(settings) as running:
        yield running


@pytest.fixture
async def cloud(imaged: LocalBackend, tmp_path: Path) -> AsyncIterator[Cloud]:
    """
    A cloud of sites over ``imaged``, closed afterwards.
    """
    built = await build_cloud(imaged, tmp_path)
    yield built
    built.close()


@pytest.fixture
async def clouds() -> AsyncIterator[list[Cloud]]:
    """
    Clouds a test builds itself; all are closed afterwards.
    """
    built: list[Cloud] = []
    yield built
    for cloud in built:
        cloud.close()
