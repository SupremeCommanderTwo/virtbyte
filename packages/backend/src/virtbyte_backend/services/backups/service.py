"""
Backup service facade coordinating VM backup creation, verification/restore, deletion, and schedules.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.compute import fingerprint
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.domain.task_request import TaskRequest
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import (
    BackupNotFoundError,
    BackupStateError,
    ConfirmationError,
    VmStateError,
)
from virtbyte_backend.models import VmBackup
from virtbyte_backend.repositories.backups import BackupRepository
from virtbyte_backend.schemas.backups import (
    BackupAccepted,
    BackupCreate,
    BackupRestore,
    BackupScheduleCreate,
    BackupScheduleView,
    BackupView,
)
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.backups.creation import (
    BackupCreationCoordinator,
    BackupDraft,
    clean_backup_label,
    replayed_backup,
    require_backup_node,
)
from virtbyte_backend.services.backups.schedules import BackupScheduleCoordinator
from virtbyte_backend.services.management import ManagementService
from virtbyte_contracts.commands import BackupDiskSpec, BackupSpec, CommandKind

__all__ = ["BackupService"]


class BackupService:
    """
    Coordinates durable VM backup, restore, delete, schedule execution and retention pruning.
    """

    def __init__(
        self, session: AsyncSession, admission: Admission, management: ManagementService, clock: Clock
    ) -> None:
        """
        Create the backup service.

        :param session: current database session.
        :param admission: VM locking, node readiness, idempotency and task queueing.
        :param management: stopped-guest checks.
        :param clock: clock source.
        """
        self._backups = BackupRepository(session)
        self._creation = BackupCreationCoordinator(session, admission)

        self._admission = admission
        self._management = management
        self._schedules = BackupScheduleCoordinator(session, admission, management, clock)

    async def list_backups(self, project_id: UUID, vm_id: UUID) -> list[BackupView]:
        """
        Return a VM's backups, newest first.

        :param project_id: project UUID.
        :param vm_id: VM UUID.
        :return: A VM's backups, newest first.
        """
        return [BackupView.of(backup) for backup in await self._backups.of_vm(project_id, vm_id)]

    async def create(
        self,
        vm_ref: VmRef,
        *,
        body: BackupCreate,
        context: OperationContext,
        owner_user_id: UUID | None = None,
    ) -> BackupAccepted:
        """
        Queue a checksummed backup export for a stopped or quiesced running VM.
        :param vm_ref: project-scoped VM identity.

        :param body: the requested operation parameters.
        :param context: actor, request correlation ID, and idempotency key.
        :param owner_user_id: optional creator user UUID recorded as owner.
        """
        label = clean_backup_label(body.name)
        digest = fingerprint(
            vm=vm_ref.vm_id, generation=body.expected_generation, name=label, quiesce=body.quiesce, op="backup.create"
        )
        project = await self._admission.lock_project(vm_ref.project_id)
        vm = await self._admission.lock_vm(vm_ref.project_id, vm_ref.vm_id)

        task_request = TaskRequest(context, "backup.create", digest)
        known = await self._admission.replayed(vm_ref.project_id, task_request)
        if known is not None:
            return replayed_backup(known)

        node = await require_backup_node(self._admission, vm, body.expected_generation)
        if not body.quiesce:
            await self._management.require_stopped(vm)
        elif await self._admission.guest_state(vm) not in ("running", "stopped"):
            raise VmStateError("quiesced backup requires a running or stopped guest")

        draft = BackupDraft(label, owner_user_id, quiesce=body.quiesce)
        backup, task = await self._creation.queue(project, vm, node, draft)
        self._admission.record(task, task_request, {"name": label})
        return BackupAccepted.for_backup(task, backup.id, replayed=False)

    async def restore(
        self,
        vm_ref: VmRef,
        backup_id: UUID,
        *,
        body: BackupRestore,
        context: OperationContext,
    ) -> BackupAccepted:
        """
        Queue a checksum-verified disk restore from ``backup_id`` onto a stopped VM.
        :param vm_ref: project-scoped VM identity.

        :param backup_id: backup UUID.
        :param body: the requested operation parameters.
        :param context: actor, request correlation ID, and idempotency key.
        """
        digest = fingerprint(
            vm=vm_ref.vm_id, backup=backup_id, generation=body.expected_generation, name=body.confirmation_name
        )
        vm = await self._admission.lock_vm(vm_ref.project_id, vm_ref.vm_id)

        task_request = TaskRequest(context, "backup.restore", digest)
        known = await self._admission.replayed(vm_ref.project_id, task_request)
        if known is not None:
            return BackupAccepted.for_backup(known, backup_id, replayed=True)

        backup = await self._lock_backup(vm_ref.project_id, vm_ref.vm_id, backup_id)
        if body.confirmation_name != backup.name:
            raise ConfirmationError(str(backup_id))

        if backup.state != "READY":
            raise BackupStateError(backup.state)

        node = await require_backup_node(self._admission, vm, body.expected_generation)
        await self._management.require_stopped(vm)
        backup.state = "RESTORING"

        disks = [
            BackupDiskSpec.model_validate({**item, "sha256": backup.checksums.get(str(item.get("volume_name")))})
            for item in (backup.disks or [])
        ]
        spec = BackupSpec(backup_id=backup.id, disks=disks, verify_checksums=True)
        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.BACKUP_RESTORE, spec))
        self._admission.record(task, task_request)
        return BackupAccepted.for_backup(task, backup.id, replayed=False)

    async def delete(
        self,
        vm_ref: VmRef,
        backup_id: UUID,
        *,
        expected_generation: int,
        context: OperationContext,
    ) -> BackupAccepted:
        """
        Queue removal of a backup archive on the host and its metadata record.
        :param vm_ref: project-scoped VM identity.

        :param backup_id: backup UUID.
        :param expected_generation: generation the caller saw.
        :param context: actor, request correlation ID, and idempotency key.
        """
        digest = fingerprint(vm=vm_ref.vm_id, backup=backup_id, generation=expected_generation, op="backup.delete")
        vm = await self._admission.lock_vm(vm_ref.project_id, vm_ref.vm_id)

        task_request = TaskRequest(context, "backup.delete", digest)
        known = await self._admission.replayed(vm_ref.project_id, task_request)
        if known is not None:
            return BackupAccepted.for_backup(known, backup_id, replayed=True)

        backup = await self._lock_backup(vm_ref.project_id, vm_ref.vm_id, backup_id)
        if backup.state not in ("READY", "FAILED"):
            raise BackupStateError(backup.state)

        node = await require_backup_node(self._admission, vm, expected_generation)
        backup.state = "DELETING"
        spec = BackupSpec(backup_id=backup.id, disks=[])

        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.BACKUP_DELETE, spec))
        self._admission.record(task, task_request)
        return BackupAccepted.for_backup(task, backup.id, replayed=False)

    async def list_schedules(self, project_id: UUID, vm_id: UUID) -> list[BackupScheduleView]:
        """
        List recurring backup schedules attached to ``vm_id``.

        :param project_id: project UUID.
        :param vm_id: VM UUID.
        :return: The list of recurring backup schedules attached to ``vm_id``.
        """
        return await self._schedules.list_schedules(project_id, vm_id)

    async def create_schedule(
        self,
        project_id: UUID,
        vm_id: UUID,
        *,
        body: BackupScheduleCreate,
        owner_user_id: UUID | None = None,
    ) -> BackupScheduleView:
        """
        Attach a recurring cron backup schedule with retention count to a VM.

        :param project_id: project UUID.
        :param vm_id: VM UUID.
        :param body: the requested operation parameters.
        :param owner_user_id: optional creator user UUID recorded as owner.
        """
        return await self._schedules.create_schedule(project_id, vm_id, body=body, owner_user_id=owner_user_id)

    async def delete_schedule(self, project_id: UUID, vm_id: UUID, schedule_id: UUID) -> None:
        """
        Delete a backup schedule belonging to ``vm_id``.

        :param project_id: project UUID.
        :param vm_id: VM UUID.
        :param schedule_id: schedule UUID.
        """
        await self._schedules.delete_schedule(project_id, vm_id, schedule_id)

    async def run_due_schedules(self) -> int:
        """
        Queue enabled due backup schedules. Successful backup settlement applies retention.

        :return: count of scheduled backup tasks queued.
        """
        return await self._schedules.run_due_schedules()

    async def _lock_backup(self, project_id: UUID, vm_id: UUID, backup_id: UUID) -> VmBackup:
        """
        Lock and return one backup row owned by ``(project_id, vm_id)``.

        :param project_id: project UUID.
        :param vm_id: VM UUID.
        :param backup_id: backup UUID.
        """
        backup = await self._backups.lock(project_id, vm_id, backup_id)
        if backup is None:
            raise BackupNotFoundError(str(backup_id))

        return backup
