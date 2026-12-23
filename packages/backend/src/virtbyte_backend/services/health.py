"""
Readiness: the database answers and its schema is the one this code needs.
"""

from virtbyte_backend.db import Database
from virtbyte_backend.errors import DatabaseUnavailableError, SchemaOutdatedError
from virtbyte_backend.migrations.runner import head_revision
from virtbyte_backend.repositories.schema import SchemaRepository

__all__ = ["HealthService"]


class HealthService:
    """
    Answers whether this backend can serve requests that need the database.
    """

    def __init__(self, database: Database) -> None:
        """
        Create the service.

        :param database: the database to ask; readiness opens its own short transaction, so a
            broken database is reported rather than failing the request's session.
        """
        self._database = database

    async def require_ready(self) -> None:
        """
        Require a reachable database whose schema is at the revision this code expects.

        :raises DatabaseUnavailableError: if the database cannot be asked.
        :raises SchemaOutdatedError: if it is at another revision.
        """
        revision = await self._revision()
        if revision != head_revision():
            raise SchemaOutdatedError(str(revision))

    async def _revision(self) -> str | None:
        """
        Return the database's schema revision.

        :raises DatabaseUnavailableError: if the database cannot be asked.
        :return: The database's schema revision.
        """
        try:
            async with self._database.transaction() as session:
                return await SchemaRepository(session).revision()
        except Exception as error:
            # Any failure to reach or query the database means the same thing here: not ready.
            raise DatabaseUnavailableError("database unavailable") from error
