"""
Reconcile desired VM state against hypervisor observations and queue bounded repair tasks.
"""

from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.compute import fingerprint
from virtbyte_backend.domain.events import EventKind, InfrastructureNotice
from virtbyte_backend.domain.freshness import FreshnessPolicy, is_stale
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.reconciliation import (
    DesiredVmState,
    DriftKind,
    ObservedVmState,
    ReconcileAssessment,
    RepairAction,
    assess_vm_drift,
)
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.domain.task_request import TaskRequest
from virtbyte_backend.errors import NodeUnavailableError, NotManagedError, PlacementRefusedError, VmBusyError
from virtbyte_backend.models import DiscoveredVm, ManagedVm, Node, OperationTask
from virtbyte_backend.repositories.inventory import InventoryRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.services.admission import Admission, require_current
from virtbyte_backend.services.management import ManagementService
from virtbyte_contracts.agent import CAPABILITY_CLEANUP, CAPABILITY_CONFIGURE, CAPABILITY_VM_ACTIONS
from virtbyte_contracts.commands import CleanupSpec, CommandKind, ConfigureSpec, HardwareProfile

__all__ = ["ReconciliationService"]

MIB: Final[int] = 1 << 20


class ReconciliationService:
    """
    Detects desired-vs-observed VM drift on online nodes and admits repair tasks.
    """

    # layout-parameters: Reconciliation needs its transaction, admission, management, freshness policy and clock.
    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        management: ManagementService,
        policy: FreshnessPolicy,
        clock: Clock,
    ) -> None:
        """
        Create the reconciliation service.

        :param session: the request's or worker's database session.
        :param admission: VM locking, node readiness, idempotency and task queuing.
        :param management: disk layout helper shared with configuration and cleanup.
        :param policy: node freshness thresholds.
        :param clock: clock returning the current UTC time.
        """
        self._admission = admission
        self._management = management
        self._policy = policy
        self._clock = clock

        self._nodes = NodeRepository(session)
        self._vms = ManagedVmRepository(session)
        self._inventory = InventoryRepository(session)
        self._storage = StorageRepository(session)

    async def reconcile_node(self, node_id: object, *, auto_repair: bool = False) -> int:
        """
        Scan one node's VMs for drift against latest observations, updating drift state and events.

        :param node_id: the node UUID to reconcile.
        :param auto_repair: whether to queue safe idempotent power repairs automatically.
        :return: number of VMs whose drift status changed or was repaired.
        """
        from uuid import UUID

        resolved_id = node_id if isinstance(node_id, UUID) else UUID(str(node_id))
        node = await self._nodes.lock(resolved_id)
        if node is None or node.revoked:
            return 0

        now = self._clock()
        failed = node.hypervisor_error is not None or node.connection_error is not None
        stale = is_stale(received_at=node.hypervisor_received_at, failed=failed, now=now, policy=self._policy)
        if stale:
            return 0

        vms = await self._vms.node_vms_for_reconcile(node.id)
        discovered = {guest.domain_uuid: guest for guest in await self._vms.discovered_on_node(node.id)}
        active_vm_ids = await self._vms.active_task_vm_ids([vm.id for vm in vms])

        changes = 0
        for vm in vms:
            guest = discovered.get(vm.libvirt_uuid)
            plan = _assess_vm(vm, guest, has_active_task=vm.id in active_vm_ids)

            changes += self._apply_drift(node, vm, plan, now)
            should_repair = auto_repair and plan.safe_to_auto_repair
            if should_repair and plan.drift_kind is not None:
                await self._try_auto_repair(vm, node, plan, now)

        return changes

    async def repair_vm(
        self,
        project_id: object,
        vm_id: object,
        *,
        expected_generation: int,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Queue a bounded repair task for a drifted managed VM.

        :param project_id: project owning the VM.
        :param vm_id: the VM UUID.
        :param expected_generation: generation the caller saw.
        :param context: actor, request correlation ID, and idempotency key.
        :raises NotManagedError: if no automatic repair applies.
        :raises PlacementRefusedError: if cleanup repair is blocked by a reuse fence.
        :return: The accepted task, including its replay status.
        """
        from uuid import UUID

        pid = project_id if isinstance(project_id, UUID) else UUID(str(project_id))
        vid = vm_id if isinstance(vm_id, UUID) else UUID(str(vm_id))
        digest = fingerprint(vm=vid, generation=expected_generation, op="vm.reconcile")

        vm = await self._admission.lock_vm(pid, vid)

        task_request = TaskRequest(context, "vm.reconcile", digest)
        replay = await self._admission.replayed(pid, task_request)
        if replay is not None:
            return TaskAccepted.of(replay, replayed=True)

        require_current(vm, expected_generation)
        guest = await self._vms.discovered(vm.node_id, vm.libvirt_uuid)
        plan = _assess_vm(vm, guest, has_active_task=False)
        if plan.repair_action in (RepairAction.NONE, RepairAction.MANUAL):
            raise NotManagedError(str(vid))

        task = await self._queue_repair(vm, plan)
        self._admission.record(
            task,
            task_request,
            {"drift": plan.drift_kind.value if plan.drift_kind else "none", "repair": plan.repair_action.value},
        )
        return TaskAccepted.of(task, replayed=False)

    def _apply_drift(self, node: Node, vm: ManagedVm, plan: ReconcileAssessment, now: object) -> int:
        """
        Update ``vm.drift_kind`` and record transition events without duplicate noise.

        :param node: owning node.
        :param vm: managed VM row.
        :param plan: assessment for this poll cycle.
        :param now: current timestamp.
        :return: ``1`` if drift state transitioned, else ``0``.
        """
        from datetime import datetime

        timestamp = now if isinstance(now, datetime) else self._clock()
        if plan.drift_kind is None:
            if vm.drift_kind is None:
                return 0

            vm.drift_kind = None
            vm.drift_detected_at = None
            self._inventory.record_event(
                node, InfrastructureNotice(EventKind.VM_DRIFT_RESOLVED, timestamp, vm.libvirt_uuid, vm.name)
            )
            return 1

        if vm.drift_kind == plan.drift_kind.value:
            return 0

        vm.drift_kind = plan.drift_kind.value
        vm.drift_detected_at = timestamp
        self._inventory.record_event(
            node,
            InfrastructureNotice(
                EventKind.VM_DRIFT_DETECTED,
                timestamp,
                vm.libvirt_uuid,
                vm.name,
                details={"drift_kind": plan.drift_kind.value, "repair_action": plan.repair_action.value},
            ),
        )
        return 1

    async def _try_auto_repair(self, vm: ManagedVm, node: Node, plan: ReconcileAssessment, now: object) -> None:
        """
        Attempt bounded automatic repair without letting refusals fail node observation sync.

        :param vm: drifted VM.
        :param node: its node.
        :param plan: safe repair assessment.
        :param now: current timestamp.
        """
        from datetime import datetime

        timestamp = now if isinstance(now, datetime) else self._clock()
        try:
            task = await self._queue_repair(vm, plan)
        except NodeUnavailableError, NotManagedError, PlacementRefusedError, VmBusyError:
            return

        self._admission.record_system(
            task,
            "reconciler",
            "vm.reconcile.auto",
            {
                "drift": plan.drift_kind.value if plan.drift_kind else DriftKind.POWER_MISMATCH.value,
                "repair": plan.repair_action.value,
            },
        )
        self._inventory.record_event(
            node,
            InfrastructureNotice(
                EventKind.VM_REPAIR_QUEUED,
                timestamp,
                vm.libvirt_uuid,
                vm.name,
                details={"repair_action": plan.repair_action.value},
            ),
        )

    async def _queue_repair(self, vm: ManagedVm, plan: ReconcileAssessment) -> OperationTask:
        """
        Build and insert the durable task corresponding to ``plan.repair_action``.

        :param vm: locked managed VM.
        :param plan: non-manual repair assessment.
        :return: And insert the durable task corresponding to ``plan.repair_action``.
        """
        if plan.repair_action in (RepairAction.START, RepairAction.SHUTDOWN):
            kind = CommandKind.START if plan.repair_action is RepairAction.START else CommandKind.SHUTDOWN
            node = await self._admission.ready_node(vm.node_id, kind, CAPABILITY_VM_ACTIONS)
            return await self._admission.queue(vm, node, TaskIntent(kind))

        if plan.repair_action is RepairAction.REDEFINE:
            node = await self._admission.ready_node(vm.node_id, CommandKind.CONFIGURE, CAPABILITY_CONFIGURE)
            layout = await self._management.disk_layout(vm)
            spec = ConfigureSpec(
                vcpus=vm.vcpus,
                memory_mib=max(64, vm.memory_bytes // MIB),
                hardware=HardwareProfile.model_validate(vm.hardware or {}),
                storage_pool_uuid=layout.storage_pool_uuid,
                data_disk_count=layout.data_disk_count,
                has_seed=layout.has_seed,
                attached_disks=layout.attached_disks,
            )
            return await self._admission.queue(vm, node, TaskIntent(CommandKind.CONFIGURE, spec))

        node = await self._admission.ready_node(vm.node_id, CommandKind.CLEANUP, CAPABILITY_CLEANUP)
        if await self._storage.is_fenced(vm.id):
            raise PlacementRefusedError("retained disk cleanup is permanently fenced for this VM")

        cleanup_layout = await self._management.disk_layout(vm, only="RETAINED", include_attached=False)
        cleanup = CleanupSpec(
            storage_pool_uuid=cleanup_layout.storage_pool_uuid,
            data_disk_count=cleanup_layout.data_disk_count,
            has_seed=cleanup_layout.has_seed,
        )
        return await self._admission.queue(vm, node, TaskIntent(CommandKind.CLEANUP, cleanup))


def _assess_vm(vm: ManagedVm, guest: DiscoveredVm | None, *, has_active_task: bool) -> ReconcileAssessment:
    """
    Convert persisted and discovered rows to domain facts for drift assessment.

    :param vm: current managed VM.
    :param guest: latest discovered domain, if any.
    :param has_active_task: whether a pending operation owns the VM.
    """
    desired = DesiredVmState(
        vm.adopted, vm.deleted_at is not None, vm.origin, vm.desired_power, vm.vcpus, vm.memory_bytes
    )
    observed = ObservedVmState(
        guest.state if guest is not None else None,
        guest.vcpus if guest is not None else None,
        guest.memory_bytes if guest is not None else None,
    )
    return assess_vm_drift(desired, observed, has_active_task=has_active_task)
