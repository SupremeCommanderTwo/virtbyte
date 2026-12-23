"""
Recurring backup schedule admission and dispatch.
"""

import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.backups import InvalidCronError, next_cron_run
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.errors import (
    BackupScheduleNotFoundError,
    InvalidRequestError,
)
from virtbyte_backend.models import BackupSchedule
from virtbyte_backend.repositories.backups import BackupRepository
from virtbyte_backend.schemas.backups import BackupScheduleCreate, BackupScheduleView
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.backups.creation import (
    MAX_NAME_LENGTH,
    BackupCreationCoordinator,
    BackupDraft,
    clean_backup_label,
    require_backup_node,
)
from virtbyte_backend.services.management import ManagementService
from virtbyte_contracts import VirtbyteError

__all__ = ["BackupScheduleCoordinator"]

LOGGER = logging.getLogger(__name__)


class BackupScheduleCoordinator:
    """
    Manages recurring cron backup schedules and executes due backup triggers.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        management: ManagementService,
        clock: Clock,
    ) -> None:
        """
        Bind schedule persistence and shared backup admission.

        :param session: shared request database session.
        :param admission: VM locking, node readiness, and task queue helper.
        :param management: stopped-guest check service.
        :param clock: clock source.
        """
        self._session = session
        self._backups = BackupRepository(session)
        self._creation = BackupCreationCoordinator(session, admission)

        self._admission = admission
        self._management = management
        self._clock = clock

    async def list_schedules(self, project_id: UUID, vm_id: UUID) -> list[BackupScheduleView]:
        """
        List recurring backup schedules attached to ``vm_id``.

        :param project_id: project UUID.
        :param vm_id: VM UUID.
        :return: The list of recurring backup schedules attached to ``vm_id``.
        """
        return [BackupScheduleView.of(s) for s in await self._backups.schedules_of_vm(project_id, vm_id)]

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
        label = clean_backup_label(body.name)
        cron_expr = body.cron_expr.strip()
        try:
            next_run = next_cron_run(cron_expr, self._clock())
        except InvalidCronError as error:
            raise InvalidRequestError(str(error)) from error

        vm = await self._admission.lock_vm(project_id, vm_id)
        schedule = BackupSchedule(
            project_id=project_id,
            owner_user_id=owner_user_id if owner_user_id is not None else vm.owner_user_id,
            vm_id=vm.id,
            name=label,
            cron_expr=cron_expr,
            retention_count=body.retention_count,
            enabled=True,
            next_run_at=next_run,
        )
        await self._backups.add_schedule(schedule)
        return BackupScheduleView.of(schedule)

    async def delete_schedule(self, project_id: UUID, vm_id: UUID, schedule_id: UUID) -> None:
        """
        Delete a backup schedule belonging to ``vm_id``.

        :param project_id: project UUID.
        :param vm_id: VM UUID.
        :param schedule_id: schedule UUID.
        """
        schedule = await self._backups.get_schedule(project_id, vm_id, schedule_id)
        if schedule is None:
            raise BackupScheduleNotFoundError(str(schedule_id))

        await self._backups.delete_schedule(schedule)

    async def run_due_schedules(self) -> int:
        """
        Queue due enabled backup schedules. Successful backup settlement applies retention.

        :return: count of scheduled backup tasks queued.
        """
        now = self._clock()
        queued = 0
        for schedule in await self._backups.due_schedules(now):
            schedule.last_run_at = now
            schedule.next_run_at = next_cron_run(schedule.cron_expr, now)

            try:
                async with self._session.begin_nested():
                    await self._run_one_schedule(schedule, now)
            except VirtbyteError as error:
                LOGGER.info("Backup schedule %s skipped: %s", schedule.id, error)
                continue

            queued += 1

        return queued

    async def _run_one_schedule(self, schedule: BackupSchedule, now: datetime) -> None:
        """
        Queue one scheduled backup using the same admission checks as manual backups.

        :param schedule: due schedule row.
        :param now: current timestamp.
        """
        project = await self._admission.lock_project(schedule.project_id)
        vm = await self._admission.lock_vm(schedule.project_id, schedule.vm_id)
        node = await require_backup_node(self._admission, vm, vm.generation)
        await self._management.require_stopped(vm)

        suffix = now.strftime("-%Y%m%d-%H%M%S")
        prefix_length = MAX_NAME_LENGTH - len(suffix)
        label = f"{schedule.name[:prefix_length]}{suffix}"

        draft = BackupDraft(label, schedule.owner_user_id, schedule_id=schedule.id)
        _, task = await self._creation.queue(project, vm, node, draft)
        self._admission.record_system(task, "backup-scheduler", "backup.scheduled", {"name": label})
