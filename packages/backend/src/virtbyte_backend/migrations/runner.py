"""
Run Alembic from Python, over the application's async engine.
"""

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

__all__ = ["head_revision", "upgrade"]

SCRIPT_LOCATION = Path(__file__).parent


def head_revision() -> str:
    """
    Return the newest revision this code knows how to migrate to.
    """
    config = Config()
    config.set_main_option("script_location", str(SCRIPT_LOCATION))
    head = ScriptDirectory.from_config(config).get_current_head()
    if head is None:
        raise RuntimeError("the migrations have no head revision")

    return head


async def upgrade(database_url: str, revision: str = "head") -> None:
    """
    Bring the database schema up to ``revision``.

    :param database_url: a SQLAlchemy async URL of the database to migrate.
    :param revision: the target revision; ``head`` is the newest one.
    """
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(_upgrade_on, revision)
    finally:
        await engine.dispose()


def _upgrade_on(connection: Connection, revision: str) -> None:
    """
    Run the upgrade on a synchronous view of an open connection.

    :param connection: the connection Alembic migrates through.
    :param revision: the target revision.
    """
    config = Config()
    config.set_main_option("script_location", str(SCRIPT_LOCATION))
    config.attributes["connection"] = connection
    command.upgrade(config, revision)
