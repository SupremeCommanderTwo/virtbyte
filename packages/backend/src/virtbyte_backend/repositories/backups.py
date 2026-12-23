"""
Persistence queries and writes for VM backups and backup schedules.
"""

from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import BackupSchedule, VmBackup

__all__ = ["BackupRepository"]

DEFAULT_DUE_SCHEDULES_LIMIT: Final = 20


class BackupRepository:
    """
    Queries and writes for ``vm_backups`` and ``backup_schedules``.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: current database session.
        """
        self._session = session

    async def of_vm(self, project_id: UUID, vm_id: UUID) -> list[VmBackup]:
        """
        Return all backups of a VM, newest first.

        :param project_id: owning project UUID.
        :param vm_id: VM UUID.
        :return: All backups of a VM, newest first.
        """
        statement = (
            select(VmBackup)
            .where(VmBackup.project_id == project_id, VmBackup.vm_id == vm_id)
            .order_by(VmBackup.created_at.desc(), VmBackup.id.desc())
        )
        return list((await self._session.scalars(statement)).all())

    async def of_schedule(self, schedule_id: UUID) -> list[VmBackup]:
        """
        Return backups produced under ``schedule_id``, newest first.

        :param schedule_id: schedule UUID.
        :return: Backups produced under ``schedule_id``, newest first.
        """
        statement = (
            select(VmBackup)
            .where(VmBackup.schedule_id == schedule_id)
            .order_by(VmBackup.created_at.desc(), VmBackup.id.desc())
        )
        return list((await self._session.scalars(statement)).all())

    async def name_taken(self, vm_id: UUID, name: str) -> bool:
        """
        Tell whether ``name`` is already used by a backup of ``vm_id`` (case-insensitive).

        :param vm_id: VM UUID.
        :param name: backup name.
        """
        statement = select(VmBackup.id).where(VmBackup.vm_id == vm_id, func.lower(VmBackup.name) == name.lower())
        return await self._session.scalar(statement) is not None

    async def get(self, backup_id: UUID) -> VmBackup | None:
        """
        Fetch a backup by primary key.

        :param backup_id: backup UUID.
        :return: A backup by primary key.
        """
        return await self._session.get(VmBackup, backup_id)

    async def lock(self, project_id: UUID, vm_id: UUID, backup_id: UUID) -> VmBackup | None:
        """
        Lock and return one backup row owned by ``(project_id, vm_id)``.

        :param project_id: project UUID.
        :param vm_id: VM UUID.
        :param backup_id: backup UUID.
        """
        statement = select(VmBackup).where(
            VmBackup.id == backup_id,
            VmBackup.project_id == project_id,
            VmBackup.vm_id == vm_id,
        )
        return await self._session.scalar(statement.with_for_update())

    async def add(self, backup: VmBackup) -> None:
        """
        Persist a newly queued backup row.

        :param backup: backup ORM model.
        """
        self._session.add(backup)
        await self._session.flush()

    async def delete(self, backup: VmBackup) -> None:
        """
        Delete a backup row from the database.

        :param backup: backup ORM model.
        """
        await self._session.delete(backup)

    async def schedules_of_vm(self, project_id: UUID, vm_id: UUID) -> list[BackupSchedule]:
        """
        List backup schedules attached to ``vm_id``.

        :param project_id: project UUID.
        :param vm_id: VM UUID.
        :return: The list of backup schedules attached to ``vm_id``.
        """
        statement = (
            select(BackupSchedule)
            .where(BackupSchedule.project_id == project_id, BackupSchedule.vm_id == vm_id)
            .order_by(BackupSchedule.id)
        )
        return list((await self._session.scalars(statement)).all())

    async def add_schedule(self, schedule: BackupSchedule) -> None:
        """
        Persist a recurring backup schedule.

        :param schedule: schedule ORM model.
        """
        self._session.add(schedule)
        await self._session.flush()

    async def get_schedule(self, project_id: UUID, vm_id: UUID, schedule_id: UUID) -> BackupSchedule | None:
        """
        Fetch one backup schedule owned by ``(project_id, vm_id)``.

        :param project_id: project UUID.
        :param vm_id: VM UUID.
        :param schedule_id: schedule UUID.
        :return: One backup schedule owned by ``(project_id, vm_id)``.
        """
        statement = select(BackupSchedule).where(
            BackupSchedule.id == schedule_id,
            BackupSchedule.project_id == project_id,
            BackupSchedule.vm_id == vm_id,
        )
        return await self._session.scalar(statement)

    async def get_schedule_by_id(self, schedule_id: UUID) -> BackupSchedule | None:
        """
        Fetch a backup schedule by primary key.

        :param schedule_id: schedule UUID.
        :return: A backup schedule by primary key.
        """
        return await self._session.get(BackupSchedule, schedule_id)

    async def delete_schedule(self, schedule: BackupSchedule) -> None:
        """
        Remove a backup schedule.

        :param schedule: schedule ORM model.
        """
        await self._session.delete(schedule)

    async def due_schedules(self, now: datetime, *, limit: int = DEFAULT_DUE_SCHEDULES_LIMIT) -> list[BackupSchedule]:
        """
        Lock and return enabled backup schedules whose ``next_run_at <= now``.

        :param now: current UTC timestamp.
        :param limit: maximum due schedules claimed in one tick.
        """
        statement = (
            select(BackupSchedule)
            .where(BackupSchedule.enabled.is_(True), BackupSchedule.next_run_at <= now)
            .order_by(BackupSchedule.next_run_at, BackupSchedule.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list((await self._session.scalars(statement)).all())
