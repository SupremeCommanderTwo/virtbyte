"""
Pure projection and candidate evaluation helpers for pre-flight VM placement checks.
"""

from dataclasses import dataclass
from uuid import UUID

from virtbyte_backend.domain.placement import (
    HOST_MEMORY_RESERVE,
    SUPPORTED_POOL_TYPES,
    Fit,
    HostFacts,
    NetworkFacts,
    PoolFacts,
    Wanted,
    judge,
)
from virtbyte_backend.domain.storage import pool_matches_policy
from virtbyte_backend.models import Network, Node, StoragePolicy, StoragePool
from virtbyte_backend.schemas.placement_capacity import CandidatePreflightView, NodeCapacityView, PoolCapacityView
from virtbyte_backend.schemas.provisioning import CandidatePair
from virtbyte_contracts.agent import CAPABILITY_RETAINED_DISKS

__all__ = ["CandidateFacts", "PlacementRequirements", "judge_candidate", "node_view", "pool_view", "resolve_pairs"]


def node_view(node: Node, host: HostFacts) -> NodeCapacityView:
    """
    Build a capacity view from node metadata and computed host facts.

    :param node: host ORM model.
    :param host: computed host placement facts.
    :return: A capacity view from node metadata and computed host facts.
    """
    avail_mem = max(0, host.memory_total_bytes - HOST_MEMORY_RESERVE - host.reserved_memory_bytes)
    return NodeCapacityView(
        id=node.id,
        name=node.name,
        cluster_id=node.cluster_id,
        online=host.online,
        maintenance=host.maintenance,
        can_provision=host.can_provision,
        can_receive_images=host.can_receive_images,
        can_cloud_init=host.can_cloud_init,
        can_retained_disks=CAPABILITY_RETAINED_DISKS in node.capabilities,
        kvm=host.kvm,
        architecture=host.architecture,
        logical_cpus=host.logical_cpus,
        reserved_vcpus=host.reserved_vcpus,
        available_vcpus=max(0, host.logical_cpus - host.reserved_vcpus),
        memory_total_bytes=host.memory_total_bytes,
        reserved_memory_bytes=host.reserved_memory_bytes,
        host_memory_reserve_bytes=HOST_MEMORY_RESERVE,
        available_memory_bytes=avail_mem,
    )


def pool_view(pool: StoragePool, reserved_bytes: int) -> PoolCapacityView:
    """
    Build a pool capacity summary with free bytes after reservations.

    :param pool: storage pool ORM model.
    :param reserved_bytes: sum of non-released disk reservations on the pool.
    :return: A pool capacity summary with free bytes after reservations.
    """
    return PoolCapacityView(
        id=pool.id,
        node_id=pool.node_id,
        name=pool.name,
        type=pool.type,
        running=pool.state == "running",
        supported=pool.type in SUPPORTED_POOL_TYPES,
        capacity_bytes=pool.capacity_bytes,
        available_bytes=pool.available_bytes,
        reserved_bytes=reserved_bytes,
        free_bytes=max(0, pool.available_bytes - reserved_bytes),
    )


def resolve_pairs(
    pairs: list[CandidatePair],
    pools_by_id: dict[UUID, StoragePool],
    nets_by_id: dict[UUID, Network],
) -> list[tuple[StoragePool, Network]]:
    """
    Resolve explicit candidate pairs or generate all valid same-node pool/network combinations.

    :param pairs: requested pairs, or empty for automatic full enumeration.
    :param pools_by_id: pools indexed by UUID.
    :param nets_by_id: networks indexed by UUID.
    :return: Explicit candidate pairs or generate all valid same-node pool/network combinations.
    """
    if pairs:
        resolved: list[tuple[StoragePool, Network]] = []
        for pair in pairs:
            pool = pools_by_id.get(pair.storage_pool_id)
            net = nets_by_id.get(pair.network_id)
            if pool is None or net is None:
                continue

            if pool.node_id == net.node_id:
                resolved.append((pool, net))

        return resolved

    by_node_nets: dict[UUID, list[Network]] = {}
    for net in nets_by_id.values():
        by_node_nets.setdefault(net.node_id, []).append(net)

    return [(pool, net) for pool in pools_by_id.values() for net in by_node_nets.get(pool.node_id, [])]


@dataclass(frozen=True, slots=True)
class CandidateFacts:
    """
    The resolved host, pool and network and their capacity observations.
    """

    node: Node
    host: HostFacts
    pool: StoragePool
    reserved_bytes: int
    network: Network


@dataclass(frozen=True, slots=True)
class PlacementRequirements:
    """
    Requested VM sizing and placement restrictions.
    """

    wanted: Wanted
    policy: StoragePolicy | None
    required_pool_id: UUID | None


def judge_candidate(candidate: CandidateFacts, requirements: PlacementRequirements) -> CandidatePreflightView:
    """
    Produce a placement verdict incorporating storage and retained-disk rules.

    :param candidate: resolved candidate facts.
    :param requirements: requested VM facts and policy restrictions.
    """
    node, host, pool = candidate.node, candidate.host, candidate.pool
    network, reserved_bytes = candidate.network, candidate.reserved_bytes
    avail_vcpus = max(0, host.logical_cpus - host.reserved_vcpus)
    avail_mem = max(0, host.memory_total_bytes - HOST_MEMORY_RESERVE - host.reserved_memory_bytes)
    free_pool = max(0, pool.available_bytes - reserved_bytes)

    reason = _extra_candidate_refusal(
        node, pool, policy=requirements.policy, required_pool_id=requirements.required_pool_id
    )
    if reason is None:
        pool_facts = PoolFacts(
            pool_id=pool.id,
            kind=pool.type,
            running=pool.state == "running",
            available_bytes=pool.available_bytes,
            reserved_bytes=reserved_bytes,
        )
        verdict = judge(host, pool_facts, NetworkFacts(network.id, network.active), requirements.wanted)
        reason = None if isinstance(verdict, Fit) else verdict

    return CandidatePreflightView(
        storage_pool_id=pool.id,
        network_id=network.id,
        node_id=node.id,
        node_name=node.name,
        fit=reason is None,
        reason=reason,
        available_vcpus=avail_vcpus,
        available_memory_bytes=avail_mem,
        free_pool_bytes=free_pool,
    )


def _extra_candidate_refusal(
    node: Node,
    pool: StoragePool,
    *,
    policy: StoragePolicy | None,
    required_pool_id: UUID | None,
) -> str | None:
    """
    Check policy and retained-disk placement preconditions before calling ``judge``.

    :param node: host node.
    :param pool: storage pool.
    :param policy: optional storage policy.
    :param required_pool_id: pool required by attached retained disks.
    """
    if required_pool_id is not None:
        if pool.id != required_pool_id:
            return "pool does not match the attached retained disks' storage pool"

        if CAPABILITY_RETAINED_DISKS not in node.capabilities:
            return "node does not support retained disk attachments"

    if policy is not None and not pool_matches_policy(pool.type, list(policy.pool_types)):
        return f"pool type {pool.type} does not match storage policy"

    return None
