"""
Live-migration evacuation planner and task-queuing helper for host maintenance entry.
"""

from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.host_evacuation import EvacuationMove, EvacuationPlan, plan_host_evacuation
from virtbyte_backend.domain.operation_context import AuditContext, OperationContext
from virtbyte_backend.domain.resilience import ClusterSnapshot
from virtbyte_backend.integrations.agent import AgentClient
from virtbyte_backend.models import ManagedVm, Node
from virtbyte_backend.repositories.resilience import ResilienceRepository
from virtbyte_backend.schemas.host_lifecycle import HostEvacuateBody, HostEvacuationMoveView
from virtbyte_backend.schemas.resilience import LiveMigrateRequest
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.resilience.migration import LiveMigrationCoordinator
from virtbyte_backend.services.resilience.planning import ClusterPlanRequest, cluster_planning_inputs
from virtbyte_contracts import VirtbyteError

__all__ = ["EvacuationBatch", "EvacuationCoordinator"]


@dataclass(frozen=True, slots=True)
class EvacuationBatch:
    """
    Outcome of planning or queuing live-migration moves ahead of host drain.
    """

    migrated_vm_ids: list[UUID] = field(default_factory=list)
    migrated_libvirt_uuids: list[UUID] = field(default_factory=list)
    migration_task_ids: list[UUID] = field(default_factory=list)
    planned_moves: list[HostEvacuationMoveView] = field(default_factory=list)
    remaining_managed_uuids: list[UUID] = field(default_factory=list)


class EvacuationCoordinator:
    """
    Plan and queue migrations within the host evacuation transaction.
    """

    def __init__(self, session: AsyncSession, admission: Admission, agents: AgentClient | None, clock: Clock) -> None:
        """
        Initialise evacuation dependencies.

        :param session: active database session.
        :param admission: admission and guest-state helper.
        :param agents: mTLS client for migration peer preparation.
        :param clock: UTC clock.
        """
        self._repo = ResilienceRepository(session)
        self._migrations = LiveMigrationCoordinator(session, admission, agents, self._repo)
        self._admission = admission
        self._clock = clock

    async def prepare(self, node: Node, body: HostEvacuateBody, audit: AuditContext) -> EvacuationBatch:
        """
        Plan and optionally queue migrations from the draining node.

        :param node: draining host.
        :param body: evacuation options.
        :param audit: actor and request correlation ID.
        :return: Evacuation plan and any queued migration task identifiers.
        """
        if body.strategy == "shutdown":
            return EvacuationBatch()

        snapshots, placements, rules = await cluster_planning_inputs(
            self._repo, self._admission, self._clock, ClusterPlanRequest(node.cluster_id, node.id)
        )

        cluster_vms = await self._repo.cluster_vms([node.id])
        vm_by_id: dict[UUID, ManagedVm] = {vm.id: vm for vm in cluster_vms}
        excluded_set = set(body.exclude_vm_uuids)
        excluded_vm_ids = frozenset(
            vm.id for vm in cluster_vms if vm.libvirt_uuid in excluded_set or vm.id in excluded_set
        )
        plan = plan_host_evacuation(
            node.id, ClusterSnapshot(snapshots, placements, rules), excluded_vms=excluded_vm_ids
        )

        return await self._apply_plan(plan, vm_by_id, body.dry_run, audit)

    async def _apply_plan(
        self, plan: EvacuationPlan, vm_by_id: dict[UUID, ManagedVm], dry_run: bool, audit: AuditContext
    ) -> EvacuationBatch:
        """
        Execute the selected migrations, or return their previews, in plan order.

        :param plan: Selected moves and unplaced guests.
        :param vm_by_id: Managed guests on the draining host.
        :param dry_run: Whether to preview without queuing work.
        :param audit: Actor and request correlation ID.
        :return: Migrations, previews and guests remaining on the source host.
        """
        batch = EvacuationBatch()
        for move in plan.moves:
            vm = vm_by_id.get(move.vm_id)
            if vm is None:
                continue

            if dry_run:
                batch.planned_moves.append(_planned_move(vm, move.target_node_id, move.target_node_name))
                continue

            queued = await _queue_one(self._migrations, vm, move, audit=audit)
            _record_queued_move(batch, vm, queued)

        for unplaced_id in plan.unplaced:
            vm = vm_by_id.get(unplaced_id)
            if vm is None:
                continue

            batch.remaining_managed_uuids.append(vm.libvirt_uuid)
            batch.planned_moves.append(
                HostEvacuationMoveView(vm_id=vm.id, vm_name=vm.display_name or vm.name, status="unplaced")
            )

        return batch


async def _queue_one(
    migrations: LiveMigrationCoordinator,
    vm: ManagedVm,
    move: EvacuationMove,
    *,
    audit: AuditContext,
) -> HostEvacuationMoveView:
    """
    Queue live migration for one VM, returning ``failed`` view status if prerequisites refuse it.

    :param migrations: live-migration coordinator.
    :param vm: managed VM to relocate.
    :param move: selected migration destination.
    :param audit: actor and request correlation ID.

    """
    preview = _planned_move(vm, move.target_node_id, move.target_node_name)
    context = OperationContext(
        audit.actor, f"{audit.request_id}:{vm.id}", f"evacuate:{vm.node_id}:{vm.id}:{vm.generation}"
    )
    try:
        op = await migrations.start_live_migration(
            vm.project_id,
            vm.id,
            LiveMigrateRequest(target_node_id=move.target_node_id, expected_generation=vm.generation),
            context=context,
        )
    except VirtbyteError:
        return preview.model_copy(update={"status": "failed"})

    return preview.model_copy(update={"status": "queued", "task_id": op.task_id})


def _planned_move(vm: ManagedVm, target_node_id: UUID, target_node_name: str) -> HostEvacuationMoveView:
    """
    Describe a planned evacuation without queuing a task.

    :param vm: managed guest to relocate.
    :param target_node_id: planned destination.
    :param target_node_name: destination name.
    :return: A planned evacuation without queuing a task.
    """
    return HostEvacuationMoveView(
        vm_id=vm.id,
        vm_name=vm.display_name or vm.name,
        target_node_id=target_node_id,
        target_node_name=target_node_name,
        status="planned",
    )


def _record_queued_move(batch: EvacuationBatch, vm: ManagedVm, move: HostEvacuationMoveView) -> None:
    """
    Record a migration result and its effect on the source host inventory.

    :param batch: Accumulated evacuation result.
    :param vm: Guest selected for migration.
    :param move: Result of the migration admission attempt.
    :return: None after recording the result.
    """
    batch.planned_moves.append(move)
    if move.status == "queued" and move.task_id is not None:
        batch.migrated_vm_ids.append(vm.id)
        batch.migrated_libvirt_uuids.append(vm.libvirt_uuid)
        batch.migration_task_ids.append(move.task_id)
        return

    batch.remaining_managed_uuids.append(vm.libvirt_uuid)
