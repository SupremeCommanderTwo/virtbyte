"""
The schema revision the database is at.
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

__all__ = ["SchemaRepository"]


class SchemaRepository:
    """
    Reads Alembic's bookkeeping table.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: an open transaction.
        """
        self._session = session

    async def revision(self) -> str | None:
        """
        Return the migration the database was last brought to, or ``None``.

        :return: The migration the database was last brought to, or ``None``.
        """
        revision: str | None = await self._session.scalar(text("SELECT version_num FROM alembic_version"))
        return revision
