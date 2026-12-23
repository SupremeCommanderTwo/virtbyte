"""
Host networking agent protocol and shared node capability / floating-IP helpers.
"""

from typing import Protocol
from uuid import UUID

from virtbyte_backend.errors import NodeNotFoundError, NodeUnavailableError
from virtbyte_backend.models import Node
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.services.admission import Admission
from virtbyte_contracts.agent import CAPABILITY_NETWORK_ADMIN
from virtbyte_contracts.networking import (
    FloatingIpSyncSpec,
    HostBondCreateSpec,
    HostBondResult,
    HostNetworkResult,
    SecurityGroupSpec,
    VirtualNetworkCreateSpec,
)

__all__ = ["NetworkAgentPort", "require_agent", "require_network_host"]


class NetworkAgentPort(Protocol):
    """
    Agent calls needed for host network and security group synchronization.
    """

    async def define_network(self, endpoint: str, *, pin: bytes, spec: VirtualNetworkCreateSpec) -> HostNetworkResult:
        """
        Define or update a libvirt virtual network on a host agent.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param spec: typed network specification.
        """
        ...

    async def delete_network(self, endpoint: str, *, pin: bytes, network_uuid: UUID) -> None:
        """
        Remove a libvirt virtual network from a host agent.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param network_uuid: libvirt network UUID.
        """
        ...

    async def define_security_group(self, endpoint: str, *, pin: bytes, spec: SecurityGroupSpec) -> None:
        """
        Install or update a libvirt nwfilter matching ``spec``.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param spec: typed firewall rules.
        """
        ...

    async def delete_security_group(self, endpoint: str, *, pin: bytes, name: str) -> None:
        """
        Remove a libvirt nwfilter by name.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param name: filter name.
        """
        ...

    async def define_bond(self, endpoint: str, *, pin: bytes, spec: HostBondCreateSpec) -> HostBondResult:
        """
        Define and activate a host link bond interface on an agent.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param spec: typed bond specification.
        """
        ...

    async def delete_bond(self, endpoint: str, *, pin: bytes, name: str) -> None:
        """
        Destroy and undefine a host link bond interface on an agent.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param name: bond interface name.
        """
        ...

    async def sync_floating_ip(self, endpoint: str, *, pin: bytes, spec: FloatingIpSyncSpec) -> None:
        """
        Bind or unbind a floating IP host filter entry on an agent.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param spec: floating IP synchronization payload.
        """
        ...


def require_agent(agent: NetworkAgentPort | None) -> NetworkAgentPort:
    """
    Require an initialized agent mTLS client for synchronous host operations.

    :param agent: configured host agent client, or ``None``.
    :raises NodeUnavailableError: if no agent client is configured.
    """
    if agent is None:
        raise NodeUnavailableError("backend has no agent client configured")

    return agent


async def require_network_host(nodes: NodeRepository, admission: Admission, node_id: UUID) -> Node:
    """
    Require a non-revoked, fresh node advertising ``host-network-v1``.

    :param nodes: node repository.
    :param admission: node freshness checker.
    :param node_id: host node UUID.
    """
    node = await nodes.get(node_id)
    if node is None:
        raise NodeNotFoundError(str(node_id))

    if node.revoked:
        raise NodeUnavailableError("node is revoked")

    admission.require_fresh(node)
    if CAPABILITY_NETWORK_ADMIN not in (node.capabilities or []):
        raise NodeUnavailableError("host does not allow network administration")

    return node
