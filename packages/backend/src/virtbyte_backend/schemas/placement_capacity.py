"""
Read-only host capacity and pre-flight VM placement schemas.
"""

from uuid import UUID

from pydantic import BaseModel

__all__ = [
    "CandidatePreflightView",
    "NetworkCapacityView",
    "NodeCapacityView",
    "PlacementCapacityView",
    "PlacementPreflightResponse",
    "PoolCapacityView",
]


class NodeCapacityView(BaseModel):
    """
    Effective CPU, memory, and runtime capability headroom of one host node.
    """

    id: UUID
    name: str
    cluster_id: UUID
    online: bool
    maintenance: bool
    can_provision: bool
    can_receive_images: bool
    can_cloud_init: bool
    can_retained_disks: bool
    kvm: bool
    architecture: str
    logical_cpus: int
    reserved_vcpus: int
    available_vcpus: int
    memory_total_bytes: int
    reserved_memory_bytes: int
    host_memory_reserve_bytes: int
    available_memory_bytes: int


class PoolCapacityView(BaseModel):
    """
    Effective free storage capacity of one pool after existing reservations.
    """

    id: UUID
    node_id: UUID
    name: str
    type: str
    running: bool
    supported: bool
    capacity_bytes: int
    available_bytes: int
    reserved_bytes: int
    free_bytes: int


class NetworkCapacityView(BaseModel):
    """
    Availability state of one virtual network.
    """

    id: UUID
    node_id: UUID
    name: str
    active: bool


class PlacementCapacityView(BaseModel):
    """
    Snapshot of host, storage pool, and network capacity constraints used for pre-save validation.
    """

    require_kvm: bool
    host_memory_reserve_bytes: int
    supported_architecture: str
    supported_pool_types: list[str]
    nodes: list[NodeCapacityView]
    pools: list[PoolCapacityView]
    networks: list[NetworkCapacityView]


class CandidatePreflightView(BaseModel):
    """
    Per-candidate placement verdict produced without reserving database rows.
    """

    storage_pool_id: UUID
    network_id: UUID
    node_id: UUID
    node_name: str
    fit: bool
    reason: str | None = None
    available_vcpus: int
    available_memory_bytes: int
    free_pool_bytes: int


class PlacementPreflightResponse(BaseModel):
    """
    Combined quota, image, sizing, and candidate placement verdict before submitting a save.
    """

    ok: bool
    global_errors: list[str]
    candidates: list[CandidatePreflightView]
