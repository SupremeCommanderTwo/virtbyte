"""
Virtual network lifecycle and IPAM / floating IP allocation coordinator.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.networking import InvalidIpRequestError, IpPoolExhaustedError, select_ip_from_cidr
from virtbyte_backend.errors import (
    InvalidRequestError,
    IpAllocationNotFoundError,
    NetworkingConflictError,
    NodeUnavailableError,
    ProjectNotFoundError,
    VirtualNetworkNotFoundError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import IpAllocation, Node, VirtualNetwork
from virtbyte_backend.repositories.networking import NetworkingRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.projects import ProjectRepository
from virtbyte_backend.schemas.networking import (
    IpAllocationView,
    ProjectIpAllocationRequest,
    VirtualNetworkCreate,
    VirtualNetworkView,
)
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.networking.port import (
    NetworkAgentPort,
    require_agent,
    require_network_host,
)
from virtbyte_contracts.agent import CAPABILITY_NETWORK_ADMIN
from virtbyte_contracts.networking import FloatingIpSyncSpec, VirtualNetworkCreateSpec

__all__ = ["NetworkIpamCoordinator"]


class NetworkIpamCoordinator:
    """
    Handles virtual network provisioning and IPv4 address/floating-IP allocations.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        agent: NetworkAgentPort | None,
    ) -> None:
        """
        Bind repositories and host agent port.

        :param session: shared request database session.
        :param admission: node freshness checker.
        :param agent: optional agent mTLS client.
        """
        self._repo = NetworkingRepository(session)
        self._nodes = NodeRepository(session)
        self._projects = ProjectRepository(session)
        self._admission = admission
        self._agent = agent

    async def list_networks(self, *, node_id: UUID | None = None) -> list[VirtualNetworkView]:
        """
        List managed virtual networks across nodes or filtered to ``node_id``.

        :param node_id: optional host node UUID filter.
        :return: The list of managed virtual networks across nodes or filtered to ``node_id``.
        """
        return [VirtualNetworkView.of(net) for net in await self._repo.list_networks(node_id=node_id)]

    async def create_network(self, request: VirtualNetworkCreate) -> VirtualNetworkView:
        """
        Create or update a libvirt virtual network on ``request.node_id`` and record it.

        :param request: virtual network create payload.
        :raises NodeUnavailableError: if the host lacks ``host-network-v1`` or agent client is unset.
        :raises NetworkingConflictError: if a network of that name already exists on the host.
        """
        node = await require_network_host(self._nodes, self._admission, request.node_id)
        if await self._repo.find_by_node_and_name(node.id, request.name) is not None:
            raise NetworkingConflictError(f"virtual network {request.name} already exists on host")

        try:
            spec = VirtualNetworkCreateSpec(
                name=request.name,
                forward_mode=request.forward_mode,
                bridge_name=request.bridge_name,
                vlan_id=request.vlan_id,
                cidr=request.cidr,
                gateway_ip=request.gateway_ip,
                dhcp_start=request.dhcp_start,
                dhcp_end=request.dhcp_end,
                autostart=request.autostart,
            )
        except ValueError as error:
            raise InvalidRequestError(str(error)) from error

        agent = require_agent(self._agent)
        try:
            applied = await agent.define_network(node.endpoint, pin=node.certificate_sha256, spec=spec)
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

        record = VirtualNetwork(
            cluster_id=node.cluster_id,
            node_id=node.id,
            libvirt_uuid=applied.network_uuid,
            name=spec.name,
            forward_mode=spec.forward_mode,
            bridge_name=applied.bridge or spec.bridge_name,
            vlan_id=spec.vlan_id,
            cidr=spec.cidr,
            gateway_ip=spec.gateway_ip,
            dhcp_start=spec.dhcp_start,
            dhcp_end=spec.dhcp_end,
            state="ACTIVE" if applied.active else "INACTIVE",
        )
        await self._repo.add_network(record)
        return VirtualNetworkView.of(record)

    async def delete_network(self, network_id: UUID) -> None:
        """
        Remove a managed virtual network from its host agent and delete its record.

        :param network_id: managed virtual network UUID.
        """
        network = await self._repo.lock_network(network_id)
        if network is None:
            raise VirtualNetworkNotFoundError(str(network_id))

        node = await self._nodes.get(network.node_id)
        await _delete_remote_network(self._agent, node, network.libvirt_uuid)

        await self._repo.delete_network(network)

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
        rows = await self._repo.list_allocations(
            network_id=network_id,
            project_id=project_id,
            visible_to_user_id=visible_to_user_id,
            shared_ids=shared_ids,
        )
        return [IpAllocationView.of(row) for row in rows]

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
        network = await self._repo.lock_network(network_id)
        if network is None:
            raise VirtualNetworkNotFoundError(str(network_id))

        if network.cidr is None:
            raise InvalidRequestError("network has no configured IPv4 CIDR for IPAM")

        if await self._projects.get(project_id) is None:
            raise ProjectNotFoundError(str(project_id))

        used = await self._repo.allocated_ips(network.id)
        try:
            ip = select_ip_from_cidr(
                network.cidr,
                gateway_ip=network.gateway_ip,
                allocated=used,
                requested_ip=body.requested_ip,
            )
        except (InvalidIpRequestError, IpPoolExhaustedError) as error:
            raise NetworkingConflictError(str(error)) from error

        allocation = IpAllocation(
            virtual_network_id=network.id,
            project_id=project_id,
            owner_user_id=owner_user_id,
            vm_id=body.vm_id if not body.is_floating else None,
            ip_address=ip,
            mac=body.mac,
            is_floating=body.is_floating,
            bound_vm_id=body.vm_id if body.is_floating else None,
        )
        await self._repo.add_allocation(allocation)
        return IpAllocationView.of(allocation)

    async def bind_floating_ip(self, project_id: UUID, allocation_id: UUID, *, vm_id: UUID | None) -> IpAllocationView:
        """
        Assign or unassign a floating IP allocation to/from ``vm_id`` within ``project_id``.

        :param project_id: owning project UUID.
        :param allocation_id: floating IP allocation UUID.
        :param vm_id: target VM UUID, or ``None`` to unassign.
        """
        allocation = await self._repo.lock_allocation(allocation_id)
        if allocation is None or allocation.project_id != project_id:
            raise IpAllocationNotFoundError(str(allocation_id))

        if not allocation.is_floating:
            raise InvalidRequestError("only floating IP allocations may be rebound dynamically")

        previous_vm_id = allocation.bound_vm_id
        allocation.bound_vm_id = vm_id
        if vm_id is not None:
            await self._sync_floating(project_id, vm_id, allocation, action="bind")
        elif previous_vm_id is not None:
            await self._sync_floating(project_id, previous_vm_id, allocation, action="unbind")

        return IpAllocationView.of(allocation)

    async def release_ip(self, project_id: UUID, allocation_id: UUID) -> None:
        """
        Release an IPAM reservation or floating IP owned by ``project_id``.

        :param project_id: owning project UUID.
        :param allocation_id: allocation UUID.
        """
        allocation = await self._repo.lock_allocation(allocation_id)
        if allocation is None or allocation.project_id != project_id:
            raise IpAllocationNotFoundError(str(allocation_id))

        if allocation.is_floating and allocation.bound_vm_id is not None:
            await self._sync_floating(project_id, allocation.bound_vm_id, allocation, action="unbind")

        await self._repo.delete_allocation(allocation)

    async def _sync_floating(self, project_id: UUID, vm_id: UUID, allocation: IpAllocation, *, action: str) -> None:
        """
        Synchronize a floating IP on the VM's host agent when available.

        :param project_id: owning project.
        :param vm_id: target VM.
        :param allocation: floating IP allocation.
        :param action: bind or unbind.
        """
        vm = await self._repo.find_vm(project_id, vm_id)
        if vm is None or self._agent is None:
            return

        node = await self._nodes.get(vm.node_id)
        if node is None or node.revoked:
            return

        if CAPABILITY_NETWORK_ADMIN not in (node.capabilities or []):
            return

        fixed = await self._repo.vm_fixed_ip(vm.id)
        sync_fn = getattr(self._agent, "sync_floating_ip", None)
        if sync_fn is None:
            return

        spec = FloatingIpSyncSpec(
            allocation_id=allocation.id,
            floating_ip=allocation.ip_address,
            action="bind" if action == "bind" else "unbind",
            target_ip=fixed.ip_address if fixed else None,
            mac=allocation.mac or (fixed.mac if fixed else None),
        )
        try:
            await sync_fn(node.endpoint, pin=node.certificate_sha256, spec=spec)
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error


async def _delete_remote_network(agent: NetworkAgentPort | None, node: Node | None, libvirt_uuid: UUID | None) -> None:
    """
    Delete ``libvirt_uuid`` from ``node`` when an active agent channel exists.

    :param agent: optional agent mTLS port.
    :param node: host node row, if found.
    :param libvirt_uuid: agent-side libvirt network UUID.
    """
    if agent is None or node is None:
        return

    if node.revoked or libvirt_uuid is None:
        return

    try:
        await agent.delete_network(node.endpoint, pin=node.certificate_sha256, network_uuid=libvirt_uuid)
    except AgentError as error:
        raise NodeUnavailableError(str(error)) from error
