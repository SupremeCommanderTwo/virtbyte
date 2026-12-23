"""
Scheduled task dispatch protocols and execution helpers for VM power, snapshots, backups, and metering.
"""

import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID, uuid4

from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.task_intent import PowerAction
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.models import ScheduledTask
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.backups import BackupAccepted, BackupCreate
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.snapshots import SnapshotAccepted, SnapshotCreate
from virtbyte_contracts import VirtbyteError
from virtbyte_contracts.commands import CommandKind

__all__ = [
    "ProjectMeterDispatcher",
    "ScheduleDispatchers",
    "VmBackupDispatcher",
    "VmPowerDispatcher",
    "VmSnapshotDispatcher",
    "dispatch_due_schedule",
]


class VmPowerDispatcher(Protocol):
    """
    Protocol decoupling scheduled task ticks from ``ComputeService``.
    """

    async def request_action(
        self,
        vm_ref: VmRef,
        action: PowerAction,
        *,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Queue a VM power command on behalf of a scheduled task.
        :param vm_ref: project-scoped VM identity.

        :param action: requested power command, generation and delay.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted task, including its replay status.
        """
        ...


class VmSnapshotDispatcher(Protocol):
    """
    Protocol decoupling scheduled snapshot ticks from ``SnapshotService``.
    """

    async def create(
        self,
        project_id: UUID,
        vm_id: UUID,
        *,
        body: SnapshotCreate,
        context: OperationContext,
    ) -> SnapshotAccepted:
        """
        Queue a VM snapshot on behalf of a scheduled task.

        :param project_id: owning project UUID.
        :param vm_id: target VM UUID.
        :param body: the requested operation parameters.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted snapshot operation and corresponding task.
        """
        ...


class VmBackupDispatcher(Protocol):
    """
    Protocol decoupling scheduled backup ticks from ``BackupService``.
    """

    async def create(
        self,
        vm_ref: VmRef,
        *,
        body: BackupCreate,
        context: OperationContext,
    ) -> BackupAccepted:
        """
        Queue a VM backup on behalf of a scheduled task.
        :param vm_ref: project-scoped VM identity.

        :param body: the requested operation parameters.
        :param context: actor, request correlation ID, and idempotency key.
        """
        ...


class ProjectMeterDispatcher(Protocol):
    """
    Protocol decoupling scheduled metering ticks from ``TenancyService``.
    """

    async def sample_usage(self, project_id: UUID) -> object:
        """
        Record an immediate metering usage snapshot for ``project_id``.

        :param project_id: target project UUID.
        """
        ...


@dataclass(frozen=True, slots=True)
class ScheduleDispatchers:
    """
    Optional execution services for supported recurring actions.
    """

    power: VmPowerDispatcher | None = None
    snapshots: VmSnapshotDispatcher | None = None
    backups: VmBackupDispatcher | None = None
    metering: ProjectMeterDispatcher | None = None


async def dispatch_due_schedule(
    row: ScheduledTask,
    vms: ManagedVmRepository,
    *,
    dispatchers: ScheduleDispatchers,
    now: datetime,
) -> str:
    """
    Dispatch one due ``ScheduledTask`` action safely and return its execution status label.

    :param row: due ``ScheduledTask`` row.
    :param vms: VM repository for verifying VM ownership and generation.
    :param dispatchers: execution services available during this tick.
    :param now: current UTC timestamp.
    """
    if row.action == "sample_usage" and (metering := dispatchers.metering) is not None:
        with contextlib.suppress(VirtbyteError):
            await metering.sample_usage(row.project_id)
            return "COMPLETED"

        return "SKIPPED:metering-error"

    if row.vm_id is None:
        return "TRIGGERED"

    vm = await vms.get(row.vm_id)
    if vm is None or vm.deleted_at is not None:
        return "SKIPPED:missing-vm"

    stamp = now.strftime("%Y%m%d-%H%M")
    req_id = f"sched:{row.id}:{int(now.timestamp())}"
    context = OperationContext("system:scheduler", req_id, f"sched-{row.id}-{uuid4().hex}")
    if row.action in ("start", "shutdown") and (dispatcher := dispatchers.power) is not None:
        kind = CommandKind.START if row.action == "start" else CommandKind.SHUTDOWN
        return await _try_dispatch(
            lambda: dispatcher.request_action(
                VmRef(vm.project_id, vm.id),
                PowerAction(kind, vm.generation),
                context=context,
            )
        )

    if row.action == "snapshot" and (snapshots := dispatchers.snapshots) is not None:
        body = SnapshotCreate.model_construct(
            name=f"{row.name[:32]}-{stamp}",
            description="Scheduled snapshot",
            expected_generation=vm.generation,
            live=bool((row.payload or {}).get("live", False)),
            quiesce=bool((row.payload or {}).get("quiesce", False)),
        )
        return await _try_dispatch(lambda: snapshots.create(vm.project_id, vm.id, body=body, context=context))

    if row.action == "backup" and (backups := dispatchers.backups) is not None:
        quiesce = bool((row.payload or {}).get("quiesce", False))
        return await _try_dispatch(
            lambda: backups.create(
                VmRef(vm.project_id, vm.id),
                body=BackupCreate.model_construct(
                    name=f"{row.name[:32]}-{stamp}", expected_generation=vm.generation, quiesce=quiesce
                ),
                context=context,
            )
        )

    return "TRIGGERED"


async def _try_dispatch(op: Callable[[], Awaitable[object]]) -> str:
    """
    Execute a queued dispatch coroutine, mapping domain refusals into ``SKIPPED:vm-not-ready``.

    :param op: zero-argument coroutine factory queuing a background task.
    """
    with contextlib.suppress(VirtbyteError):
        await op()
        return "DISPATCHED"

    return "SKIPPED:vm-not-ready"
