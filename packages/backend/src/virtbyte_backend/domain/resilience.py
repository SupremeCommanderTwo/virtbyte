"""
Pure placement, HA admission, affinity/anti-affinity and DRS rebalance planners (Slices 29-31).

No database, HTTP or libvirt access happens here.
"""

from dataclasses import dataclass
from statistics import pstdev
from typing import Final
from uuid import UUID

__all__ = [
    "AffinitySpec",
    "ClusterSnapshot",
    "DrsProposal",
    "HaPlan",
    "NodeSnapshot",
    "PlacementSimulation",
    "VmPlacement",
    "compute_drs_plan",
    "plan_ha_failover",
    "respects_rules",
]

DEFAULT_COMPUTE_DRS_PLAN_MAX_MOVES: Final = 5
DEFAULT_PLACEMENT_HEADROOM: Final = 1


@dataclass(frozen=True, slots=True)
class NodeSnapshot:
    """
    Normalised capacity view of one cluster node for HA/DRS planning.
    """

    node_id: UUID
    name: str
    healthy: bool
    maintenance: bool
    total_vcpus: int
    total_memory_bytes: int
    used_vcpus: int
    used_memory_bytes: int

    @property
    def eligible(self) -> bool:
        """
        Return whether the node can accept HA restarts or DRS migrations.

        :return: Whether the node can accept HA restarts or DRS migrations.
        """
        return self.healthy and not self.maintenance and self.total_vcpus > 0 and self.total_memory_bytes > 0


@dataclass(frozen=True, slots=True)
class VmPlacement:
    """
    Managed guest sizing and current node placement.
    """

    vm_id: UUID
    node_id: UUID
    vcpus: int
    memory_bytes: int
    running: bool


@dataclass(frozen=True, slots=True)
class AffinitySpec:
    """
    Parsed VM/Host affinity or anti-affinity rule.
    """

    rule_type: str
    vm_ids: frozenset[UUID]
    node_ids: frozenset[UUID]


@dataclass(frozen=True, slots=True)
class HaPlan:
    """
    Deterministic HA restart placement plan after a node failure.
    """

    restarts: tuple[tuple[UUID, UUID], ...]
    skipped: dict[UUID, str]


@dataclass(frozen=True, slots=True)
class DrsProposal:
    """
    Single proposed DRS VM migration that reduces cluster load imbalance.
    """

    vm_id: UUID
    source_node_id: UUID
    target_node_id: UUID
    reason: str
    imbalance_before: float
    imbalance_after: float


@dataclass(frozen=True, slots=True)
class ClusterSnapshot:
    """
    Node, VM and affinity facts from the same cluster observation.
    """

    nodes: list[NodeSnapshot]
    vms: list[VmPlacement]
    rules: list[AffinitySpec]


class PlacementSimulation:
    """
    Mutable resource reservations and guest assignments for one planning pass.
    """

    def __init__(self, cluster: ClusterSnapshot) -> None:
        """
        Initialize reservations and placements from the cluster snapshot.

        :param cluster: current nodes, guest placements and affinity rules.
        """
        self.usage = {node.node_id: [node.used_vcpus, node.used_memory_bytes] for node in cluster.nodes}
        self.vm_nodes = {vm.vm_id: vm.node_id for vm in cluster.vms}
        self.rules = cluster.rules

    def assign(self, vm: VmPlacement, target_id: UUID) -> None:
        """
        Reserve target capacity and record the new placement.

        :param vm: VM being assigned.
        :param target_id: selected destination.
        """
        self.usage[target_id][0] += vm.vcpus
        self.usage[target_id][1] += vm.memory_bytes
        self.vm_nodes[vm.vm_id] = target_id

    def move(self, vm: VmPlacement, target_id: UUID) -> None:
        """
        Release source capacity and reserve the selected destination.

        :param vm: VM being migrated.
        :param target_id: destination node.
        """
        source_id = self.vm_nodes[vm.vm_id]
        self.usage[source_id][0] = max(0, self.usage[source_id][0] - vm.vcpus)
        self.usage[source_id][1] = max(0, self.usage[source_id][1] - vm.memory_bytes)
        self.assign(vm, target_id)

    def can_place(self, vm: VmPlacement, target: NodeSnapshot, headroom: float = DEFAULT_PLACEMENT_HEADROOM) -> bool:
        """
        Check planned capacity and affinity before assigning a VM.

        :param vm: candidate VM.
        :param target: candidate host.
        :param headroom: permitted fraction of host capacity.
        """
        used_cpu, used_mem = self.usage[target.node_id]
        fits_cpu = used_cpu + vm.vcpus <= target.total_vcpus * headroom
        fits_mem = used_mem + vm.memory_bytes <= target.total_memory_bytes * headroom
        return fits_cpu and fits_mem and respects_rules(vm.vm_id, target.node_id, self.vm_nodes, self.rules)

    def least_loaded(
        self, vm: VmPlacement, candidates: list[NodeSnapshot], headroom: float = DEFAULT_PLACEMENT_HEADROOM
    ) -> NodeSnapshot | None:
        """
        Find the least loaded host that can place the candidate VM.

        :param vm: candidate VM.
        :param candidates: eligible host snapshots.
        :param headroom: permitted fraction of host capacity.
        :return: The least loaded host that can place the candidate VM.
        """
        scored = [
            (self._load_after_assignment(vm, node), str(node.node_id), node)
            for node in candidates
            if self.can_place(vm, node, headroom)
        ]
        best = min(scored, key=lambda item: (item[0], item[1]), default=None)
        return best[2] if best is not None else None

    def imbalance(self, eligible: dict[UUID, NodeSnapshot]) -> float:
        """
        Compute the standard deviation of per-host peak resource load ratios.

        :param eligible: eligible node snapshots.
        :return: The standard deviation of per-host peak resource load ratios.
        """
        ratios = [
            max(self.usage[nid][0] / node.total_vcpus, self.usage[nid][1] / node.total_memory_bytes)
            for nid, node in eligible.items()
        ]
        return pstdev(ratios) if len(ratios) >= 2 else 0.0

    def imbalance_after_move(self, eligible: dict[UUID, NodeSnapshot], vm: VmPlacement, target_id: UUID) -> float:
        """
        Evaluate a hypothetical move without copying or mutating all placement maps.

        :param eligible: eligible node snapshots.
        :param vm: VM being considered.
        :param target_id: candidate destination.
        """
        source_id = self.vm_nodes[vm.vm_id]
        ratios = [self._load_after_move(node, vm, source_id, target_id) for node in eligible.values()]
        return pstdev(ratios) if len(ratios) >= 2 else 0.0

    def _load_after_assignment(self, vm: VmPlacement, node: NodeSnapshot) -> float:
        """
        Compute the proposed target's peak CPU/memory load.

        :param vm: candidate VM.
        :param node: target host.
        :return: The proposed target's peak CPU/memory load.
        """
        used_cpu, used_mem = self.usage[node.node_id]
        return max(
            (used_cpu + vm.vcpus) / node.total_vcpus,
            (used_mem + vm.memory_bytes) / node.total_memory_bytes,
        )

    def _load_after_move(self, node: NodeSnapshot, vm: VmPlacement, source_id: UUID, target_id: UUID) -> float:
        """
        Compute peak host load if a candidate VM is moved.

        :param node: host whose load is evaluated.
        :param vm: candidate VM.
        :param source_id: current host.
        :param target_id: destination host.
        :return: Peak host load if a candidate VM is moved.
        """
        used_cpu, used_mem = self.usage[node.node_id]
        if node.node_id == source_id:
            used_cpu = max(0, used_cpu - vm.vcpus)
            used_mem = max(0, used_mem - vm.memory_bytes)
        elif node.node_id == target_id:
            used_cpu += vm.vcpus
            used_mem += vm.memory_bytes

        return max(used_cpu / node.total_vcpus, used_mem / node.total_memory_bytes)


def plan_ha_failover(failed_node_id: UUID, cluster: ClusterSnapshot, *, admission_control_percent: int) -> HaPlan:
    """
    Assign surviving healthy hosts for protected running VMs from a failed host.

    :param failed_node_id: offline or fenced host identifier.
    :param cluster: current node, guest and rule facts.
    :param admission_control_percent: spare headroom reserved by admission control.
    """
    simulation = PlacementSimulation(cluster)
    headroom = max(0.1, (100 - admission_control_percent) / 100.0)
    candidates = [node for node in cluster.nodes if node.node_id != failed_node_id and node.eligible]
    victims = sorted(
        (vm for vm in cluster.vms if vm.node_id == failed_node_id and vm.running),
        key=lambda item: (item.memory_bytes, item.vcpus, str(item.vm_id)),
        reverse=True,
    )

    restarts: list[tuple[UUID, UUID]] = []
    skipped: dict[UUID, str] = {}
    for vm in victims:
        chosen = simulation.least_loaded(vm, candidates, headroom)
        if chosen is None:
            skipped[vm.vm_id] = "no eligible host satisfied HA headroom and affinity rules"
            continue

        restarts.append((vm.vm_id, chosen.node_id))
        simulation.assign(vm, chosen.node_id)

    return HaPlan(restarts=tuple(restarts), skipped=skipped)


def compute_drs_plan(
    cluster: ClusterSnapshot, *, target_imbalance_percent: int, max_moves: int = DEFAULT_COMPUTE_DRS_PLAN_MAX_MOVES
) -> tuple[float, list[DrsProposal]]:
    """
    Evaluate cluster load skew and emit migration proposals that reduce imbalance.

    :param cluster: current node, guest and rule facts.
    :param target_imbalance_percent: acceptable load skew percentage.
    :param max_moves: maximum recommendations per evaluation cycle.
    """
    eligible = {node.node_id: node for node in cluster.nodes if node.eligible}
    if len(eligible) < 2:
        return (0.0, [])

    simulation = PlacementSimulation(cluster)
    movable = [vm for vm in cluster.vms if vm.running and vm.node_id in eligible]
    initial_imbalance = simulation.imbalance(eligible)
    proposals: list[DrsProposal] = []
    threshold = target_imbalance_percent / 100.0

    for _ in range(max_moves):
        current_skew = simulation.imbalance(eligible)
        if current_skew <= threshold:
            break

        move = _best_balancing_move(simulation, eligible, movable, current_skew)
        if move is None:
            break

        proposals.append(_record_proposal(simulation, move, current_skew))

    return (round(initial_imbalance * 100.0, 2), proposals)


def respects_rules(vm_id: UUID, target_node_id: UUID, vm_node: dict[UUID, UUID], rules: list[AffinitySpec]) -> bool:
    """
    Check whether placing ``vm_id`` on ``target_node_id`` violates any affinity rule.

    :param vm_id: candidate VM UUID.
    :param target_node_id: destination node UUID.
    :param vm_node: current VM-to-node map.
    :param rules: enabled affinity rules.
    """
    for rule in rules:
        if vm_id not in rule.vm_ids:
            continue

        host_mismatch = rule.rule_type == "vm_to_host_must" and bool(rule.node_ids)
        if host_mismatch and target_node_id not in rule.node_ids:
            return False

        if rule.rule_type == "vm_anti_affinity":
            peers = [vm_node.get(peer) for peer in rule.vm_ids if peer != vm_id]
            if target_node_id in peers:
                return False

        if rule.rule_type == "vm_affinity":
            peers = [vm_node.get(peer) for peer in rule.vm_ids if peer != vm_id and vm_node.get(peer) is not None]
            if peers and any(peer_node != target_node_id for peer_node in peers):
                return False

    return True


def _best_balancing_move(
    simulation: PlacementSimulation, eligible: dict[UUID, NodeSnapshot], movable: list[VmPlacement], current_skew: float
) -> tuple[VmPlacement, UUID, float] | None:
    """
    Choose the first candidate attaining the best improved cluster imbalance.

    :param simulation: current simulated resource reservations and placements.
    :param eligible: eligible cluster hosts.
    :param movable: running VMs on eligible hosts.
    :param current_skew: current cluster imbalance.
    """
    best: tuple[VmPlacement, UUID, float] | None = None
    for vm in movable:
        source_id = simulation.vm_nodes[vm.vm_id]
        for target_id, target in eligible.items():
            if target_id == source_id or not simulation.can_place(vm, target):
                continue

            next_skew = simulation.imbalance_after_move(eligible, vm, target_id)
            improves_best = best is None or next_skew < best[2]
            if next_skew + 0.01 < current_skew and improves_best:
                best = (vm, target_id, next_skew)

    return best


def _record_proposal(
    simulation: PlacementSimulation, move: tuple[VmPlacement, UUID, float], current_skew: float
) -> DrsProposal:
    """
    Apply the selected move and describe its balancing benefit.

    :param simulation: current planning state.
    :param move: selected guest, destination and resulting skew.
    :param current_skew: imbalance before the migration.
    """
    vm, target_id, next_skew = move
    source_id = simulation.vm_nodes[vm.vm_id]
    simulation.move(vm, target_id)
    return DrsProposal(
        vm_id=vm.vm_id,
        source_node_id=source_id,
        target_node_id=target_id,
        reason=f"reduce cluster load skew from {current_skew * 100:.1f}% to {next_skew * 100:.1f}%",
        imbalance_before=round(current_skew * 100.0, 2),
        imbalance_after=round(next_skew * 100.0, 2),
    )
