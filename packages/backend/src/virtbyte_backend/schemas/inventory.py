"""
Request and response models of the inventory API.
"""

from uuid import UUID

from virtbyte_backend.domain.events import EventKind
from virtbyte_backend.models import DiscoveredVm, InfrastructureEvent, Network, Node, StoragePool
from virtbyte_backend.schemas.common import unix_ms
from virtbyte_backend.schemas.pagination import BackwardPage, ForwardPage, Identified
from virtbyte_contracts.observation import StoragePoolState, VmRuntimeState

__all__ = ["EventItem", "EventPage", "NetworkItem", "NetworkPage", "PoolItem", "PoolPage", "VmItem", "VmPage"]


class VmItem(Identified):
    """
    A discovered VM; discovery is read-only and adopts nothing.
    """

    domain_uuid: UUID
    name: str
    state: VmRuntimeState
    vcpus: int
    memory_bytes: int
    node_id: UUID
    node_name: str
    cluster_id: UUID
    cluster_name: str
    first_seen_at_unix_ms: int
    state_changed_at_unix_ms: int
    # The node's VM list is old or its last scan failed, so the state may have moved.
    stale: bool

    @classmethod
    def of(cls, vm: DiscoveredVm, node: Node, cluster_name: str, *, stale: bool) -> VmItem:
        """
        Build the API view of a VM.

        :param vm: the VM.
        :param node: the node it is on.
        :param cluster_name: the name of the node's cluster.
        :param stale: whether the node inventory is outdated.
        :return: The API view of a VM.
        """
        return cls(
            id=vm.id,
            domain_uuid=vm.domain_uuid,
            name=vm.name,
            state=VmRuntimeState(vm.state),
            vcpus=vm.vcpus,
            memory_bytes=vm.memory_bytes,
            node_id=node.id,
            node_name=node.name,
            cluster_id=node.cluster_id,
            cluster_name=cluster_name,
            first_seen_at_unix_ms=unix_ms(vm.first_seen_at),
            state_changed_at_unix_ms=unix_ms(vm.state_changed_at),
            stale=stale,
        )


class VmPage(ForwardPage[VmItem]):
    """
    A page of VMs.
    """


class EventItem(Identified):
    """
    One recorded infrastructure event.
    """

    kind: EventKind
    cluster_id: UUID
    node_id: UUID
    node_name: str
    domain_uuid: UUID | None
    details: dict[str, object]
    recorded_at_unix_ms: int

    @classmethod
    def of(cls, event: InfrastructureEvent, node_name: str) -> EventItem:
        """
        Build the API view of an event.

        :param event: the event.
        :param node_name: the name of the node it is about.
        :return: The API view of an event.
        """
        return cls(
            id=event.id,
            kind=EventKind(event.kind),
            cluster_id=event.cluster_id,
            node_id=event.node_id,
            node_name=node_name,
            domain_uuid=event.domain_uuid,
            details=event.details,
            recorded_at_unix_ms=unix_ms(event.recorded_at),
        )


class EventPage(BackwardPage[EventItem]):
    """
    A page of events, newest first.
    """


class PoolItem(Identified):
    """
    A storage pool a node reported. Capacity is host data, not a reservation.
    """

    pool_uuid: UUID
    name: str
    type: str
    state: StoragePoolState
    capacity_bytes: int
    allocation_bytes: int
    available_bytes: int
    target_path: str | None
    node_id: UUID
    node_name: str
    cluster_id: UUID
    cluster_name: str
    shared: bool = False
    shared_key: str | None = None
    # The node's last scan is old or its storage query failed.
    stale: bool

    @classmethod
    def of(cls, pool: StoragePool, node: Node, cluster_name: str, *, stale: bool) -> PoolItem:
        """
        Build the API view of a storage pool.

        :param pool: the storage pool.
        :param node: the node it is on.
        :param cluster_name: the name of the node's cluster.
        :param stale: whether the node inventory is outdated.
        :return: The API view of a storage pool.
        """
        return cls(
            id=pool.id,
            pool_uuid=pool.pool_uuid,
            name=pool.name,
            type=pool.type,
            state=StoragePoolState(pool.state),
            capacity_bytes=pool.capacity_bytes,
            allocation_bytes=pool.allocation_bytes,
            available_bytes=pool.available_bytes,
            target_path=pool.target_path,
            node_id=node.id,
            node_name=node.name,
            cluster_id=node.cluster_id,
            cluster_name=cluster_name,
            shared=pool.shared_key is not None,
            shared_key=pool.shared_key,
            stale=stale,
        )


class PoolPage(ForwardPage[PoolItem]):
    """
    A page of storage pools.
    """


class NetworkItem(Identified):
    """
    A libvirt network a node reported; equal names on two hosts are not equality.
    """

    network_uuid: UUID
    name: str
    active: bool
    bridge: str | None
    forward_mode: str | None
    node_id: UUID
    node_name: str
    cluster_id: UUID
    cluster_name: str
    stale: bool

    @classmethod
    def of(cls, network: Network, node: Node, cluster_name: str, *, stale: bool) -> NetworkItem:
        """
        Build the API view of a network.

        :param network: the network.
        :param node: the node it is on.
        :param cluster_name: the name of the node's cluster.
        :param stale: whether the node inventory is outdated.
        :return: The API view of a network.
        """
        return cls(
            id=network.id,
            network_uuid=network.network_uuid,
            name=network.name,
            active=network.active,
            bridge=network.bridge,
            forward_mode=network.forward_mode,
            node_id=node.id,
            node_name=node.name,
            cluster_id=node.cluster_id,
            cluster_name=cluster_name,
            stale=stale,
        )


class NetworkPage(ForwardPage[NetworkItem]):
    """
    A page of networks.
    """
