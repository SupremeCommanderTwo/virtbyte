"""
Persistence queries and writes for virtual networks, IPAM allocations, floating IPs and security groups.
"""

from uuid import UUID

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import HostBond, IpAllocation, ManagedVm, SecurityGroup, VirtualNetwork

__all__ = ["NetworkingRepository"]


class NetworkingRepository:
    """
    Database operations for ``virtual_networks``, ``ip_allocations`` and ``security_groups``.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: current database session.
        """
        self._session = session

    async def list_networks(self, *, node_id: UUID | None = None) -> list[VirtualNetwork]:
        """
        List managed virtual networks, optionally filtered by host node.

        :param node_id: optional host node UUID filter.
        :return: The list of managed virtual networks, optionally filtered by host node.
        """
        statement = select(VirtualNetwork)
        if node_id is not None:
            statement = statement.where(VirtualNetwork.node_id == node_id)

        statement = statement.order_by(VirtualNetwork.created_at.desc(), VirtualNetwork.id.desc())
        return list((await self._session.scalars(statement)).all())

    async def lock_network(self, network_id: UUID) -> VirtualNetwork | None:
        """
        Lock a virtual network row so IPAM allocation serializes cleanly.

        :param network_id: virtual network UUID.
        """
        statement = select(VirtualNetwork).where(VirtualNetwork.id == network_id).with_for_update()
        return await self._session.scalar(statement)

    async def find_by_node_and_name(self, node_id: UUID, name: str) -> VirtualNetwork | None:
        """
        Find a virtual network on ``node_id`` by exact name.

        :param node_id: host node UUID.
        :param name: libvirt network name.
        :return: A virtual network on ``node_id`` by exact name.
        """
        statement = select(VirtualNetwork).where(VirtualNetwork.node_id == node_id, VirtualNetwork.name == name)
        return await self._session.scalar(statement)

    async def add_network(self, network: VirtualNetwork) -> None:
        """
        Insert a new managed virtual network row.

        :param network: virtual network ORM model.
        """
        self._session.add(network)
        await self._session.flush()

    async def delete_network(self, network: VirtualNetwork) -> None:
        """
        Delete a managed virtual network row.

        :param network: virtual network ORM model.
        """
        await self._session.delete(network)

    async def list_allocations(
        self,
        *,
        network_id: UUID | None = None,
        project_id: UUID | None = None,
        visible_to_user_id: UUID | None = None,
        shared_ids: set[UUID] | None = None,
    ) -> list[IpAllocation]:
        """
        List IPAM allocations filtered by network, project, and optional ownership visibility.

        :param network_id: optional virtual network UUID.
        :param project_id: optional owning project UUID.
        :param visible_to_user_id: optional user UUID restricting visibility when scoped to own.
        :param shared_ids: explicit ACL-shared allocation UUIDs.
        :return: The list of iPAM allocations filtered by network, project, and optional ownership visibility.
        """
        statement = select(IpAllocation)
        if network_id is not None:
            statement = statement.where(IpAllocation.virtual_network_id == network_id)

        if project_id is not None:
            statement = statement.where(IpAllocation.project_id == project_id)

        if visible_to_user_id is not None:
            filter_expr: ColumnElement[bool] = IpAllocation.owner_user_id == visible_to_user_id
            if shared_ids:
                filter_expr = or_(filter_expr, IpAllocation.id.in_(shared_ids))

            statement = statement.where(filter_expr)

        statement = statement.order_by(IpAllocation.id)
        return list((await self._session.scalars(statement)).all())

    async def allocated_ips(self, network_id: UUID) -> set[str]:
        """
        Return all IP strings currently allocated on ``network_id``.

        :param network_id: virtual network UUID.
        :return: All IP strings currently allocated on ``network_id``.
        """
        statement = select(IpAllocation.ip_address).where(IpAllocation.virtual_network_id == network_id)
        return set((await self._session.scalars(statement)).all())

    async def lock_allocation(self, allocation_id: UUID) -> IpAllocation | None:
        """
        Lock and return an IP allocation row.

        :param allocation_id: allocation UUID.
        """
        statement = select(IpAllocation).where(IpAllocation.id == allocation_id).with_for_update()
        return await self._session.scalar(statement)

    async def add_allocation(self, allocation: IpAllocation) -> None:
        """
        Persist a newly reserved IPAM allocation or floating IP.

        :param allocation: allocation ORM model.
        """
        self._session.add(allocation)
        await self._session.flush()

    async def delete_allocation(self, allocation: IpAllocation) -> None:
        """
        Release an IPAM allocation or floating IP.

        :param allocation: allocation ORM model.
        """
        await self._session.delete(allocation)

    async def list_security_groups(
        self,
        project_id: UUID,
        *,
        visible_to_user_id: UUID | None = None,
        shared_ids: set[UUID] | None = None,
    ) -> list[SecurityGroup]:
        """
        List security groups belonging to ``project_id``.

        :param project_id: project UUID.
        :param visible_to_user_id: optional user UUID restricting visibility when scoped to own.
        :param shared_ids: explicit ACL-shared security group UUIDs.
        :return: The list of security groups belonging to ``project_id``.
        """
        statement = select(SecurityGroup).where(SecurityGroup.project_id == project_id)
        if visible_to_user_id is not None:
            filter_expr: ColumnElement[bool] = SecurityGroup.owner_user_id == visible_to_user_id
            if shared_ids:
                filter_expr = or_(filter_expr, SecurityGroup.id.in_(shared_ids))

            statement = statement.where(filter_expr)

        statement = statement.order_by(SecurityGroup.id)
        return list((await self._session.scalars(statement)).all())

    async def lock_security_group(self, project_id: UUID, group_id: UUID) -> SecurityGroup | None:
        """
        Lock and return one security group inside ``project_id``.

        :param project_id: project UUID.
        :param group_id: security group UUID.
        """
        statement = (
            select(SecurityGroup)
            .where(SecurityGroup.id == group_id, SecurityGroup.project_id == project_id)
            .with_for_update()
        )
        return await self._session.scalar(statement)

    async def security_group_name_taken(self, project_id: UUID, name: str) -> bool:
        """
        Return whether ``name`` already exists in ``project_id``.

        :param project_id: project UUID.
        :param name: security group name.
        :return: Whether ``name`` already exists in ``project_id``.
        """
        statement = select(SecurityGroup.id).where(SecurityGroup.project_id == project_id, SecurityGroup.name == name)
        return await self._session.scalar(statement) is not None

    async def add_security_group(self, group: SecurityGroup) -> None:
        """
        Persist a project security group.

        :param group: security group ORM model.
        """
        self._session.add(group)
        await self._session.flush()

    async def delete_security_group(self, group: SecurityGroup) -> None:
        """
        Delete a project security group.

        :param group: security group ORM model.
        """
        await self._session.delete(group)

    async def list_bonds(self, *, node_id: UUID | None = None) -> list[HostBond]:
        """
        List host link bonds, optionally filtered by node UUID.

        :param node_id: optional host node UUID filter.
        :return: The list of host link bonds, optionally filtered by node UUID.
        """
        statement = select(HostBond)
        if node_id is not None:
            statement = statement.where(HostBond.node_id == node_id)

        statement = statement.order_by(HostBond.created_at.desc(), HostBond.id.desc())
        return list((await self._session.scalars(statement)).all())

    async def find_bond_by_node_and_name(self, node_id: UUID, name: str) -> HostBond | None:
        """
        Find an existing host bond on ``node_id`` by interface name.

        :param node_id: host node UUID.
        :param name: bond interface name.
        :return: An existing host bond on ``node_id`` by interface name.
        """
        statement = select(HostBond).where(HostBond.node_id == node_id, HostBond.name == name)
        return await self._session.scalar(statement)

    async def lock_bond(self, bond_id: UUID) -> HostBond | None:
        """
        Lock and return a host bond row by primary key.

        :param bond_id: host bond UUID.
        """
        statement = select(HostBond).where(HostBond.id == bond_id).with_for_update()
        return await self._session.scalar(statement)

    async def add_bond(self, bond: HostBond) -> None:
        """
        Persist a newly defined host link bond row.

        :param bond: host bond ORM model.
        """
        self._session.add(bond)
        await self._session.flush()

    async def delete_bond(self, bond: HostBond) -> None:
        """
        Remove a host bond ORM row.

        :param bond: host bond ORM model.
        """
        await self._session.delete(bond)

    async def find_vm(self, project_id: UUID, vm_id: UUID) -> ManagedVm | None:
        """
        Look up a non-deleted VM belonging to ``project_id``.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        """
        statement = select(ManagedVm).where(
            ManagedVm.id == vm_id, ManagedVm.project_id == project_id, ManagedVm.deleted_at.is_(None)
        )
        return await self._session.scalar(statement)

    async def vm_fixed_ip(self, vm_id: UUID) -> IpAllocation | None:
        """
        Return the first non-floating IPAM reservation attached to ``vm_id``.

        :param vm_id: managed VM UUID.
        :return: The first non-floating IPAM reservation attached to ``vm_id``.
        """
        statement = select(IpAllocation).where(IpAllocation.vm_id == vm_id, IpAllocation.is_floating.is_(False))
        return await self._session.scalar(statement)
