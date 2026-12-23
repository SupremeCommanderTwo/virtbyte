"""
SQLAlchemy repository for cluster Distributed Virtual Switches, Port Groups, and host sync tracking.
"""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.errors import DuplicateError
from virtbyte_backend.models import DistributedPortGroup, DistributedSwitch, DistributedSwitchHostState, Node

__all__ = ["VdsRepository"]


class VdsRepository:
    """
    Async persistence helpers for vDS switches, port groups, and per-host sync state.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Bind the request database session.

        :param session: active async session.
        """
        self._session = session

    async def list_switches(self, *, cluster_id: UUID | None = None) -> list[DistributedSwitch]:
        """
        List distributed virtual switches, optionally filtered to one cluster.

        :param cluster_id: optional cluster UUID filter.
        :return: The list of distributed virtual switches, optionally filtered to one cluster.
        """
        statement = select(DistributedSwitch).order_by(DistributedSwitch.name, DistributedSwitch.id)
        if cluster_id is not None:
            statement = statement.where(DistributedSwitch.cluster_id == cluster_id)

        return list((await self._session.scalars(statement)).all())

    async def get_switch(self, switch_id: UUID) -> DistributedSwitch | None:
        """
        Return one distributed virtual switch by UUID.

        :param switch_id: vDS UUID.
        :return: One distributed virtual switch by UUID.
        """
        return await self._session.get(DistributedSwitch, switch_id)

    async def add_switch(self, switch: DistributedSwitch) -> None:
        """
        Persist a new ``DistributedSwitch`` row or raise ``DuplicateError``.

        :param switch: ORM switch entity.
        """
        self._session.add(switch)
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError(f"distributed switch '{switch.name}' already exists in cluster") from error

    async def delete_switch(self, switch: DistributedSwitch) -> None:
        """
        Delete a distributed switch row (cascades port groups & host states).

        :param switch: ORM switch entity.
        """
        await self._session.delete(switch)
        await self._session.flush()

    async def list_portgroups(self, switch_ids: Sequence[UUID]) -> list[DistributedPortGroup]:
        """
        List all port groups belonging to ``switch_ids``.

        :param switch_ids: sequence of switch UUIDs.
        :return: All port groups belonging to ``switch_ids``.
        """
        if not switch_ids:
            return []

        statement = (
            select(DistributedPortGroup)
            .where(DistributedPortGroup.switch_id.in_(switch_ids))
            .order_by(DistributedPortGroup.is_default.desc(), DistributedPortGroup.name, DistributedPortGroup.id)
        )
        return list((await self._session.scalars(statement)).all())

    async def get_portgroup(self, switch_id: UUID, portgroup_id: UUID) -> DistributedPortGroup | None:
        """
        Return a port group scoped to ``switch_id``.

        :param switch_id: vDS UUID.
        :param portgroup_id: port group UUID.
        :return: A port group scoped to ``switch_id``.
        """
        statement = select(DistributedPortGroup).where(
            DistributedPortGroup.switch_id == switch_id, DistributedPortGroup.id == portgroup_id
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def clear_default_portgroup(self, switch_id: UUID) -> None:
        """
        Clear ``is_default`` across existing port groups before promoting a new default.

        :param switch_id: vDS UUID.
        """
        await self._session.execute(
            update(DistributedPortGroup).where(DistributedPortGroup.switch_id == switch_id).values(is_default=False)
        )

    async def add_portgroup(self, portgroup: DistributedPortGroup) -> None:
        """
        Persist a new ``DistributedPortGroup`` row or raise ``DuplicateError``.

        :param portgroup: ORM port group entity.
        """
        self._session.add(portgroup)
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError(f"port group '{portgroup.name}' already exists on this vDS") from error

    async def delete_portgroup(self, portgroup: DistributedPortGroup) -> None:
        """
        Delete a port group row.

        :param portgroup: ORM port group entity.
        """
        await self._session.delete(portgroup)
        await self._session.flush()

    async def list_host_states(self, switch_ids: Sequence[UUID]) -> list[DistributedSwitchHostState]:
        """
        Return all recorded host reconciliation rows for ``switch_ids``.

        :param switch_ids: sequence of switch UUIDs.
        :return: All recorded host reconciliation rows for ``switch_ids``.
        """
        if not switch_ids:
            return []

        statement = select(DistributedSwitchHostState).where(DistributedSwitchHostState.switch_id.in_(switch_ids))
        return list((await self._session.scalars(statement)).all())

    async def find_host_state(self, switch_id: UUID, node_id: UUID) -> DistributedSwitchHostState | None:
        """
        Look up an existing host reconciliation record for ``(switch_id, node_id)``.

        :param switch_id: vDS UUID.
        :param node_id: cluster node UUID.
        """
        statement = select(DistributedSwitchHostState).where(
            DistributedSwitchHostState.switch_id == switch_id,
            DistributedSwitchHostState.node_id == node_id,
        )
        return (await self._session.scalars(statement)).one_or_none()

    async def save_host_state(self, state: DistributedSwitchHostState) -> None:
        """
        Persist or update a ``DistributedSwitchHostState`` row.

        :param state: host sync state ORM row.
        """
        self._session.add(state)
        await self._session.flush()

    async def cluster_nodes(self, cluster_id: UUID) -> list[Node]:
        """
        List all non-revoked nodes enrolled in ``cluster_id``.

        :param cluster_id: cluster UUID.
        :return: All non-revoked nodes enrolled in ``cluster_id``.
        """
        statement = select(Node).where(Node.cluster_id == cluster_id, Node.revoked.is_(False)).order_by(Node.name)
        return list((await self._session.scalars(statement)).all())
