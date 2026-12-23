"""
Networking service facade orchestrating virtual networks, IPAM, floating IPs, security groups, and bonds.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.repositories.networking import NetworkingRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.ownership import OwnershipRepository
from virtbyte_backend.repositories.projects import ProjectRepository
from virtbyte_backend.schemas.networking import (
    HostBondCreate,
    HostBondView,
    IpAllocationView,
    ProjectIpAllocationRequest,
    SecurityGroupCreate,
    SecurityGroupView,
    VirtualNetworkCreate,
    VirtualNetworkView,
)
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.networking.networks_ipam import NetworkIpamCoordinator
from virtbyte_backend.services.networking.port import NetworkAgentPort
from virtbyte_backend.services.networking.security_bonds import SecurityAndBondCoordinator

__all__ = ["NetworkingService"]


class NetworkingService:
    """
    Orchestrates host virtual networks, IPAM reservations, floating IPs and security groups.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        agent: NetworkAgentPort | None,
    ) -> None:
        """
        Create the networking service.

        :param session: current database session.
        :param admission: node readiness & freshness checks.
        :param agent: mTLS client used to push definitions to hosts.
        """
        self._repo = NetworkingRepository(session)
        self._nodes = NodeRepository(session)
        self._projects = ProjectRepository(session)
        self._ownership = OwnershipRepository(session)

        self._admission = admission
        self._agent = agent

        self._ipam = NetworkIpamCoordinator(session, admission, agent)
        self._sec_bonds = SecurityAndBondCoordinator(session, admission, agent)

    async def list_networks(self, *, node_id: UUID | None = None) -> list[VirtualNetworkView]:
        """
        List managed virtual networks across nodes or filtered to ``node_id``.

        :param node_id: optional host node UUID filter.
        :return: The list of managed virtual networks across nodes or filtered to ``node_id``.
        """
        return await self._ipam.list_networks(node_id=node_id)

    async def create_network(self, request: VirtualNetworkCreate) -> VirtualNetworkView:
        """
        Create or update a libvirt virtual network on ``request.node_id`` and record it.

        :param request: virtual network create payload.
        """
        return await self._ipam.create_network(request)

    async def delete_network(self, network_id: UUID) -> None:
        """
        Remove a managed virtual network from its host agent and delete its record.

        :param network_id: managed virtual network UUID.
        """
        await self._ipam.delete_network(network_id)

    async def list_allocations(
        self,
        *,
        network_id: UUID | None = None,
        project_id: UUID | None = None,
        visible_to_user_id: UUID | None = None,
        shared_ids: set[UUID] | None = None,
    ) -> list[IpAllocationView]:
        """
        List IPAM leases and floating IP allocations.

        :param network_id: optional network UUID filter.
        :param project_id: optional project UUID filter.
        :param visible_to_user_id: optional user UUID restricting visibility when scoped to own.
        :param shared_ids: explicit ACL-shared allocation UUIDs.
        :return: The list of iPAM leases and floating IP allocations.
        """
        views = await self._ipam.list_allocations(
            network_id=network_id,
            project_id=project_id,
            visible_to_user_id=visible_to_user_id,
            shared_ids=shared_ids,
        )
        names = await self._ownership.owner_display_names([item.owner_user_id for item in views])
        return [
            item.model_copy(update={"owner_display_name": names.get(item.owner_user_id)})
            if item.owner_user_id is not None
            else item
            for item in views
        ]

    async def allocate_ip(
        self,
        network_id: UUID,
        *,
        body: ProjectIpAllocationRequest,
        project_id: UUID,
        owner_user_id: UUID | None = None,
    ) -> IpAllocationView:
        """
        Reserve an explicit or automatically chosen host IPv4 address from a network's CIDR.

        :param network_id: managed virtual network UUID.
        :param project_id: owning project UUID.
        :param body: the requested operation parameters.
        :param owner_user_id: optional creator user UUID recorded as owner.
        """
        view = await self._ipam.allocate_ip(network_id, body=body, project_id=project_id, owner_user_id=owner_user_id)
        if view.owner_user_id is not None:
            names = await self._ownership.owner_display_names([view.owner_user_id])
            return view.model_copy(update={"owner_display_name": names.get(view.owner_user_id)})

        return view

    async def bind_floating_ip(self, project_id: UUID, allocation_id: UUID, *, vm_id: UUID | None) -> IpAllocationView:
        """
        Assign or unassign a floating IP allocation to/from ``vm_id`` within ``project_id``.

        :param project_id: owning project UUID.
        :param allocation_id: floating IP allocation UUID.
        :param vm_id: target VM UUID, or ``None`` to unassign.
        """
        view = await self._ipam.bind_floating_ip(project_id, allocation_id, vm_id=vm_id)
        if view.owner_user_id is not None:
            names = await self._ownership.owner_display_names([view.owner_user_id])
            return view.model_copy(update={"owner_display_name": names.get(view.owner_user_id)})

        return view

    async def release_ip(self, project_id: UUID, allocation_id: UUID) -> None:
        """
        Release an IPAM reservation or floating IP owned by ``project_id``.

        :param project_id: owning project UUID.
        :param allocation_id: allocation UUID.
        """
        await self._ipam.release_ip(project_id, allocation_id)

    async def list_security_groups(
        self,
        project_id: UUID,
        *,
        visible_to_user_id: UUID | None = None,
        shared_ids: set[UUID] | None = None,
    ) -> list[SecurityGroupView]:
        """
        Return security groups defined in ``project_id`` visible to the caller.

        :param project_id: project UUID.
        :param visible_to_user_id: optional user UUID restricting visibility when scoped to own.
        :param shared_ids: explicit ACL-shared security group UUIDs.
        :return: Security groups defined in ``project_id`` visible to the caller.
        """
        views = await self._sec_bonds.list_security_groups(
            project_id,
            visible_to_user_id=visible_to_user_id,
            shared_ids=shared_ids,
        )
        names = await self._ownership.owner_display_names([item.owner_user_id for item in views])
        return [
            item.model_copy(update={"owner_display_name": names.get(item.owner_user_id)})
            if item.owner_user_id is not None
            else item
            for item in views
        ]

    async def create_security_group(
        self,
        project_id: UUID,
        *,
        body: SecurityGroupCreate,
        owner_user_id: UUID | None = None,
    ) -> SecurityGroupView:
        """
        Create a project security group containing typed directional rules.

        :param project_id: project UUID.
        :param body: the requested operation parameters.
        :param owner_user_id: optional creator user UUID recorded as owner.
        """
        view = await self._sec_bonds.create_security_group(project_id, body=body, owner_user_id=owner_user_id)
        if view.owner_user_id is not None:
            names = await self._ownership.owner_display_names([view.owner_user_id])
            return view.model_copy(update={"owner_display_name": names.get(view.owner_user_id)})

        return view

    async def delete_security_group(self, project_id: UUID, group_id: UUID) -> None:
        """
        Delete a project security group.

        :param project_id: project UUID.
        :param group_id: security group UUID.
        """
        await self._sec_bonds.delete_security_group(project_id, group_id)

    async def apply_security_group_to_node(self, project_id: UUID, group_id: UUID, node_id: UUID) -> SecurityGroupView:
        """
        Compile a project security group and push its nwfilter definition onto ``node_id``.

        :param project_id: project UUID.
        :param group_id: security group UUID.
        :param node_id: destination host node UUID.
        """
        return await self._sec_bonds.apply_security_group_to_node(project_id, group_id, node_id)

    async def list_bonds(self, *, node_id: UUID | None = None) -> list[HostBondView]:
        """
        List managed host link bonds across nodes or on one node.

        :param node_id: optional host node UUID filter.
        :return: The list of managed host link bonds across nodes or on one node.
        """
        return await self._sec_bonds.list_bonds(node_id=node_id)

    async def create_bond(self, body: HostBondCreate) -> HostBondView:
        """
        Validate, push to the host agent, and record a Linux link bond interface.

        :param body: host bond configuration request.
        """
        return await self._sec_bonds.create_bond(body)

    async def delete_bond(self, bond_id: UUID) -> None:
        """
        Destroy a managed host link bond on its agent and delete its record.

        :param bond_id: host bond UUID.
        """
        await self._sec_bonds.delete_bond(bond_id)
