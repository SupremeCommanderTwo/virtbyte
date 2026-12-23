"""
Storing and reading clusters.
"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.errors import DuplicateError
from virtbyte_backend.models import Cluster, Node

__all__ = ["ClusterRepository"]


class ClusterRepository:
    """
    Queries and writes of the ``clusters`` table.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: the unit of work's session.
        """
        self._session = session

    async def get(self, cluster_id: UUID) -> Cluster | None:
        """
        Return a cluster, or ``None``.

        :param cluster_id: the cluster.
        :return: A cluster, or ``None``.
        """
        return await self._session.get(Cluster, cluster_id)

    async def page(self, *, after: UUID | None, limit: int) -> list[Cluster]:
        """
        Return a page of clusters ordered by id.

        :param after: the last id of the previous page, or ``None``.
        :param limit: the page size.
        :return: A page of clusters ordered by id.
        """
        statement = select(Cluster).order_by(Cluster.id).limit(limit)
        if after is not None:
            statement = statement.where(Cluster.id > after)

        return list((await self._session.scalars(statement)).all())

    async def nodes_of(self, cluster_id: UUID) -> list[Node]:
        """
        Return the nodes enrolled in a cluster.

        :param cluster_id: the cluster.
        :return: The nodes enrolled in a cluster.
        """
        statement = select(Node).where(Node.cluster_id == cluster_id)
        return list((await self._session.scalars(statement)).all())

    async def add(self, cluster: Cluster) -> None:
        """
        Insert a cluster and assign its id.

        :param cluster: the new cluster.
        :raises DuplicateError: if the name is taken, ignoring case.
        """
        try:
            self._session.add(cluster)
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError(cluster.name) from error
