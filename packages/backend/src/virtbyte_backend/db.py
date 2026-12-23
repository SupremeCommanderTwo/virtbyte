"""
The database engine and sessions.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Final

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.ext.asyncio import create_async_engine as _create_async_engine

__all__ = ["Database"]

POOL_SIZE: Final[int] = 10


class Database:
    """
    An engine plus the session factory the services use.
    """

    def __init__(self, url: str) -> None:
        """
        Create the engine; no connection is opened until first use.

        :param url: a SQLAlchemy URL such as ``postgresql+asyncpg://user:pw@host/db``.
        """
        self.engine: AsyncEngine = _create_async_engine(url, pool_size=POOL_SIZE, pool_pre_ping=True)
        self._sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    def session(self) -> AsyncSession:
        """
        Open a session; the caller commits it, and closes it with ``async with``.
        """
        return self._sessions()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncSession]:
        """
        Open a session whose changes commit on success and roll back on error.

        :yields: The active database session.
        """
        async with self._sessions() as session:
            yield session
            await session.commit()

    async def dispose(self) -> None:
        """
        Close every pooled connection.
        """
        await self.engine.dispose()
