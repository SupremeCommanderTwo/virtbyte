"""
Inventory projection dataclasses and base discovered-VM join query.
"""

from dataclasses import dataclass

from sqlalchemy import Select, exists, select

from virtbyte_backend.models import Cluster, DiscoveredVm, InfrastructureEvent, ManagedVm, Network, Node, StoragePool

__all__ = ["EventRecord", "NetworkRecord", "PoolRecord", "VmRecord", "vms_query"]


@dataclass(frozen=True, slots=True)
class VmRecord:
    """
    A discovered VM with the node and cluster it runs on.
    """

    vm: DiscoveredVm
    node: Node
    cluster_name: str


@dataclass(frozen=True, slots=True)
class PoolRecord:
    """
    A storage pool with the node and cluster it belongs to.
    """

    pool: StoragePool
    node: Node
    cluster_name: str


@dataclass(frozen=True, slots=True)
class NetworkRecord:
    """
    A network with the node and cluster it belongs to.
    """

    network: Network
    node: Node
    cluster_name: str


@dataclass(frozen=True, slots=True)
class EventRecord:
    """
    An event with the node it is about.
    """

    event: InfrastructureEvent
    node_name: str


def vms_query() -> Select[DiscoveredVm, Node, str]:
    """
    Return the query that joins an unmanaged discovered VM with its node and cluster name.

    :return: The query that joins an unmanaged discovered VM with its node and cluster name.
    """
    managed = exists().where(ManagedVm.libvirt_uuid == DiscoveredVm.domain_uuid, ManagedVm.deleted_at.is_(None))
    return (
        select(DiscoveredVm, Node, Cluster.name)
        .join(Node, Node.id == DiscoveredVm.node_id)
        .join(Cluster, Cluster.id == Node.cluster_id)
        .where(~managed)
    )
