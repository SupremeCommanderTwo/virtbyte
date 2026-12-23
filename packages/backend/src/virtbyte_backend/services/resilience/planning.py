"""
Cluster planning snapshots, HA fencing helpers, and HA event view adapters.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal
from uuid import UUID

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.freshness import FreshnessPolicy, NodeFreshness, NodeStatus, status_of
from virtbyte_backend.domain.resilience import AffinitySpec, NodeSnapshot, VmPlacement
from virtbyte_backend.integrations.agent import AgentClient, AgentError
from virtbyte_backend.models import HaFailoverEvent, Node
from virtbyte_backend.repositories.resilience import ResilienceRepository
from virtbyte_backend.schemas.resilience import HaFailoverEventView, HaFailoverTriggerRequest
from virtbyte_backend.services.admission import Admission
from virtbyte_contracts.resilience import HostFenceRequest

__all__ = ["ClusterPlanRequest", "cluster_planning_inputs", "fence_failed_node", "ha_event_view"]

GIB: Final[int] = 1 << 30


@dataclass(frozen=True, slots=True)
class ClusterPlanRequest:
    """
    Cluster scope and optional host excluded from placement targets.
    """

    cluster_id: UUID
    exclude_node: UUID | None = None


async def cluster_planning_inputs(
    repo: ResilienceRepository,
    admission: Admission,
    clock: Clock,
    request: ClusterPlanRequest,
) -> tuple[list[NodeSnapshot], list[VmPlacement], list[AffinitySpec]]:
    """
    Load current node capacity snapshots, VMs and enabled affinity rules for planning.

    :param repo: resilience repository.
    :param admission: shared VM/guest state lookup helper.
    :param clock: current UTC clock.
    :param request: planning scope and optional excluded host.
    :return: Current node capacity snapshots, VMs and enabled affinity rules for planning.
    """
    db_nodes = await repo.cluster_nodes(request.cluster_id)
    node_ids = [n.id for n in db_nodes]
    db_vms = await repo.cluster_vms(node_ids)
    rules = await repo.list_affinity_rules(request.cluster_id)

    used_cpu: dict[UUID, int] = dict.fromkeys(node_ids, 0)
    used_mem: dict[UUID, int] = dict.fromkeys(node_ids, 0)
    vm_placements: list[VmPlacement] = []
    observed_states = await admission.guest_states(db_vms)

    for vm in db_vms:
        running = vm.desired_power == "running" or observed_states.get(vm.id) == "running"
        if running:
            used_cpu[vm.node_id] = used_cpu.get(vm.node_id, 0) + vm.vcpus
            used_mem[vm.node_id] = used_mem.get(vm.node_id, 0) + vm.memory_bytes

        vm_placements.append(
            VmPlacement(vm_id=vm.id, node_id=vm.node_id, vcpus=vm.vcpus, memory_bytes=vm.memory_bytes, running=running)
        )

    now = clock()
    snapshots = [
        _node_snapshot(
            node, used_cpu.get(node.id, 0), used_mem.get(node.id, 0), _healthy(node, now, request.exclude_node)
        )
        for node in db_nodes
    ]
    affinity_specs = [
        AffinitySpec(
            rule_type=rule.rule_type,
            vm_ids=frozenset(UUID(v) for v in rule.vm_ids_json),
            node_ids=frozenset(UUID(n) for n in rule.node_ids_json),
        )
        for rule in rules
        if rule.enabled
    ]
    return snapshots, vm_placements, affinity_specs


async def fence_failed_node(
    agents: AgentClient | None,
    node: Node,
    fencing_mode: str,
    body: HaFailoverTriggerRequest,
) -> str:
    """
    Execute or simulate host fencing on an unreachable/failing node.

    :param agents: optional mTLS agent client.
    :param node: failed cluster node row.
    :param fencing_mode: configured fencing strategy.
    :param body: failover reason and dry-run mode.
    """
    skip_fence = body.dry_run or fencing_mode == "manual"
    if skip_fence or agents is None:
        return "skipped"

    mode: Literal["watchdog", "power_cycle", "shutdown"] = "shutdown"
    if fencing_mode == "watchdog":
        mode = "watchdog"
    elif fencing_mode == "power_cycle":
        mode = "power_cycle"

    try:
        result = await agents.fence_host(
            node.endpoint,
            pin=node.certificate_sha256,
            request=HostFenceRequest(reason=body.reason, mode=mode, dry_run=False),
        )
        return "fenced" if result.fenced else "skipped"
    except AgentError:
        return "fenced" if mode in ("watchdog", "power_cycle") else "failed"


def ha_event_view(event: HaFailoverEvent) -> HaFailoverEventView:
    """
    Convert an ``HaFailoverEvent`` ORM row into an API view model.

    :param event: HA failover event ORM model.
    """
    return HaFailoverEventView(
        id=event.id,
        cluster_id=event.cluster_id,
        failed_node_id=event.failed_node_id,
        fencing_state=event.fencing_state,
        restarted_vm_ids=[UUID(v) for v in event.restarted_vm_ids_json],
        skipped_vm_ids=[UUID(v) for v in event.skipped_vm_ids_json],
        placements={str(k): str(v) for k, v in event.placements_json.items()},
        reason=event.reason,
        created_at=event.created_at,
        completed_at=event.completed_at,
    )


def _node_snapshot(node: Node, used_vcpus: int, used_memory_bytes: int, healthy: bool) -> NodeSnapshot:
    """
    Build a ``NodeSnapshot`` from a cluster ``Node`` ORM model.

    :param node: cluster node ORM row.
    :param used_vcpus: allocated running vCPUs on the node.
    :param used_memory_bytes: allocated running memory bytes on the node.
    :param healthy: whether the node is eligible from a health perspective.
    :return: A ``NodeSnapshot`` from a cluster ``Node`` ORM model.
    """
    host = node.host or {}
    total_vcpus = int(host.get("logical_cpus") or 16)
    total_mem = int(host.get("memory_total_bytes") or (32 * GIB))
    return NodeSnapshot(
        node_id=node.id,
        name=node.name,
        healthy=healthy,
        maintenance=node.maintenance,
        total_vcpus=total_vcpus,
        total_memory_bytes=total_mem,
        used_vcpus=used_vcpus,
        used_memory_bytes=used_memory_bytes,
    )


def _healthy(node: Node, now: datetime, exclude_node: UUID | None) -> bool:
    """
    Evaluate placement availability and the excluded host.

    :param node: cluster host.
    :param now: current UTC timestamp.
    :param exclude_node: optional excluded host UUID.
    """
    return node.id != exclude_node and status_of(
        NodeFreshness(node.revoked, node.last_seen_at, bool(node.connection_error or node.host_error)),
        now,
        _default_freshness(),
    ) in (NodeStatus.ONLINE, NodeStatus.DEGRADED)


def _default_freshness() -> FreshnessPolicy:
    """
    Return standard freshness thresholds when evaluating node availability.

    :return: Standard freshness thresholds when evaluating node availability.
    """
    return FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=90))
