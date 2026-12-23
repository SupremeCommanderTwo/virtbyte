"""
Reading and locking nodes.
"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import Cluster, Node

__all__ = ["NodeRepository"]


class NodeRepository:
    """
    Queries and writes of the ``nodes`` table.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: the unit of work's session.
        """
        self._session = session

    async def get(self, node_id: UUID) -> Node | None:
        """
        Return a node, or ``None``.

        :param node_id: the node.
        :return: A node, or ``None``.
        """
        return await self._session.get(Node, node_id)

    async def lock(self, node_id: UUID) -> Node | None:
        """
        Return a node and hold its row lock until the transaction ends.

        :param node_id: the node.
        :return: A node and hold its row lock until the transaction ends.
        """
        statement = select(Node).where(Node.id == node_id).with_for_update()
        return await self._session.scalar(statement)

    async def lock_many(self, node_ids: list[UUID]) -> None:
        """
        Lock nodes in id order, so concurrent placements cannot deadlock, and refresh them.

        :param node_ids: the nodes.
        """
        statement = select(Node).where(Node.id.in_(node_ids)).order_by(Node.id).with_for_update()
        await self._session.execute(statement.execution_options(populate_existing=True))

    async def named(self, node_id: UUID) -> tuple[Node, str] | None:
        """
        Return a node with its cluster's name, or ``None``.

        :param node_id: the node.
        :return: A node with its cluster's name, or ``None``.
        """
        statement = select(Node, Cluster.name).join(Cluster, Cluster.id == Node.cluster_id).where(Node.id == node_id)
        row = (await self._session.execute(statement)).first()
        return None if row is None else (row[0], row[1])

    async def page(self, *, cluster_id: UUID | None, after: UUID | None, limit: int) -> list[tuple[Node, str]]:
        """
        Return a page of nodes with their cluster names, ordered by id.

        :param cluster_id: only this cluster's nodes, or every node if ``None``.
        :param after: the last id of the previous page, or ``None``.
        :param limit: the page size.
        :return: A page of nodes with their cluster names, ordered by id.
        """
        statement = (
            select(Node, Cluster.name).join(Cluster, Cluster.id == Node.cluster_id).order_by(Node.id).limit(limit)
        )
        if cluster_id is not None:
            statement = statement.where(Node.cluster_id == cluster_id)

        if after is not None:
            statement = statement.where(Node.id > after)

        rows = (await self._session.execute(statement)).all()
        return [(node, name) for node, name in rows]

    async def active(self) -> list[Node]:
        """
        Return every node that is not revoked, ordered by id.

        :return: Every node that is not revoked, ordered by id.
        """
        statement = select(Node).where(Node.revoked.is_(False)).order_by(Node.id)
        return list((await self._session.scalars(statement)).all())

    async def add(self, node: Node) -> None:
        """
        Insert a node.

        :param node: the new node.
        """
        self._session.add(node)
        await self._session.flush()
