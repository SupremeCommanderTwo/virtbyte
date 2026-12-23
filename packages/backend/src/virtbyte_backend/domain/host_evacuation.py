"""
Pure placement planner for live-migrating running guests off a host entering maintenance.
"""

from dataclasses import dataclass
from uuid import UUID

from virtbyte_backend.domain.resilience import ClusterSnapshot, PlacementSimulation

__all__ = ["EvacuationMove", "EvacuationPlan", "plan_host_evacuation"]


@dataclass(frozen=True, slots=True)
class EvacuationMove:
    """
    Planned VM relocation from a draining node to a healthy cluster host.
    """

    vm_id: UUID
    target_node_id: UUID
    target_node_name: str


@dataclass(frozen=True, slots=True)
class EvacuationPlan:
    """
    Result of planning live-migration targets for running guests on a draining host.
    """

    moves: tuple[EvacuationMove, ...]
    unplaced: tuple[UUID, ...]


def plan_host_evacuation(
    source_node_id: UUID, cluster: ClusterSnapshot, *, excluded_vms: frozenset[UUID] = frozenset()
) -> EvacuationPlan:
    """
    Assign surviving healthy non-maintenance hosts for running VMs on a draining host.

    :param source_node_id: draining host UUID.
    :param cluster: current node, guest and rule facts.
    :param excluded_vms: managed VM UUIDs excluded from evacuation.
    """
    simulation = PlacementSimulation(cluster)
    candidates = [node for node in cluster.nodes if node.node_id != source_node_id and node.eligible]
    victims = sorted(
        (vm for vm in cluster.vms if vm.node_id == source_node_id and vm.running and vm.vm_id not in excluded_vms),
        key=lambda item: (item.memory_bytes, item.vcpus, str(item.vm_id)),
        reverse=True,
    )

    moves: list[EvacuationMove] = []
    unplaced: list[UUID] = []
    for vm in victims:
        chosen = simulation.least_loaded(vm, candidates)
        if chosen is None:
            unplaced.append(vm.vm_id)
            continue

        simulation.assign(vm, chosen.node_id)
        moves.append(EvacuationMove(vm_id=vm.vm_id, target_node_id=chosen.node_id, target_node_name=chosen.name))

    return EvacuationPlan(moves=tuple(moves), unplaced=tuple(unplaced))
