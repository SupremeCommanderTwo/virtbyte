"""
Persistence queries for per-user global and project-scoped resource quotas and footprint usage.
"""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.compute import UserResourceUsage
from virtbyte_backend.models import IdentityUser, ManagedVm, UserQuota, VirtualDisk, VmBackup, VmSnapshot

__all__ = ["UserQuotaRepository"]


class UserQuotaRepository:
    """
    Queries and writes for ``user_quotas`` and per-user resource footprints.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: request database session.
        """
        self._session = session

    async def lock_user(self, user_id: UUID) -> IdentityUser | None:
        """
        Lock and return an ``IdentityUser`` row to serialize concurrent quota checks for that user.

        :param user_id: target user UUID.
        """
        stmt = select(IdentityUser).where(IdentityUser.id == user_id).with_for_update()
        return await self._session.scalar(stmt)

    async def get_quota(self, user_id: UUID, project_id: UUID | None) -> UserQuota | None:
        """
        Return the global (``project_id IS NULL``) or project-scoped quota row for ``user_id``.

        :param user_id: target user UUID.
        :param project_id: optional project UUID; ``None`` returns the user's global quota.
        :return: The global (``project_id IS NULL``) or project-scoped quota row for ``user_id``.
        """
        scope = UserQuota.project_id.is_(None) if project_id is None else (UserQuota.project_id == project_id)
        stmt = select(UserQuota).where(UserQuota.user_id == user_id, scope)
        return await self._session.scalar(stmt)

    async def list_for_user(self, user_id: UUID) -> list[UserQuota]:
        """
        Return all quota entries (global and per-project) defined for ``user_id``.

        :param user_id: target user UUID.
        :return: All quota entries (global and per-project) defined for ``user_id``.
        """
        stmt = select(UserQuota).where(UserQuota.user_id == user_id).order_by(UserQuota.project_id.nullsfirst())
        return list((await self._session.scalars(stmt)).all())

    async def list_for_project(self, project_id: UUID) -> list[UserQuota]:
        """
        Return all project-scoped user quota entries configured inside ``project_id``.

        :param project_id: project UUID.
        :return: All project-scoped user quota entries configured inside ``project_id``.
        """
        stmt = select(UserQuota).where(UserQuota.project_id == project_id).order_by(UserQuota.created_at)
        return list((await self._session.scalars(stmt)).all())

    async def add(self, quota: UserQuota) -> None:
        """
        Persist a newly created ``UserQuota`` row.

        :param quota: ORM row to insert.
        """
        self._session.add(quota)
        await self._session.flush()

    async def delete(self, quota: UserQuota) -> None:
        """
        Delete an existing ``UserQuota`` row.

        :param quota: ORM row to delete.
        """
        await self._session.delete(quota)
        await self._session.flush()

    async def user_usage(self, user_id: UUID, *, project_id: UUID | None = None) -> UserResourceUsage:
        """
        Compute live VMs, vCPUs, RAM, disks, snapshots and backups owned by ``user_id``.

        :param user_id: owner user UUID.
        :param project_id: optional project filter; ``None`` sums across all projects.
        :return: Live VMs, vCPUs, RAM, disks, snapshots and backups owned by ``user_id``.
        """
        vms, vcpus, memory_bytes = await self._vm_usage(user_id, project_id=project_id)
        disk_bytes = await self._disk_usage(user_id, project_id=project_id)
        snapshot_bytes = await self._snapshot_usage(user_id, project_id=project_id)
        backup_bytes = await self._backup_usage(user_id, project_id=project_id)
        return UserResourceUsage(
            vms=vms,
            vcpus=vcpus,
            memory_bytes=memory_bytes,
            disk_bytes=disk_bytes,
            snapshot_bytes=snapshot_bytes,
            backup_bytes=backup_bytes,
        )

    async def _vm_usage(self, user_id: UUID, *, project_id: UUID | None) -> tuple[int, int, int]:
        """
        Sum live VMs, vCPUs, and RAM owned by ``user_id``.

        :param user_id: owner user UUID.
        :param project_id: optional project UUID scope.
        """
        stmt = select(
            func.count(ManagedVm.id),
            func.coalesce(func.sum(ManagedVm.vcpus), 0),
            func.coalesce(func.sum(ManagedVm.memory_bytes), 0),
        ).where(ManagedVm.owner_user_id == user_id, ManagedVm.deleted_at.is_(None))
        if project_id is not None:
            stmt = stmt.where(ManagedVm.project_id == project_id)

        vms, vcpus, memory = (await self._session.execute(stmt)).one()
        return int(vms or 0), int(vcpus or 0), int(memory or 0)

    async def _disk_usage(self, user_id: UUID, *, project_id: UUID | None) -> int:
        """
        Sum active/retained disk bytes owned by ``user_id``.

        :param user_id: owner user UUID.
        :param project_id: optional project UUID scope.
        """
        stmt = select(func.coalesce(func.sum(VirtualDisk.capacity_bytes), 0)).where(
            VirtualDisk.owner_user_id == user_id, VirtualDisk.state != "RELEASED"
        )
        if project_id is not None:
            stmt = stmt.where(VirtualDisk.project_id == project_id)

        return int(await self._session.scalar(stmt) or 0)

    async def _snapshot_usage(self, user_id: UUID, *, project_id: UUID | None) -> int:
        """
        Estimate live snapshot footprint across VMs owned by ``user_id``.

        :param user_id: owner user UUID.
        :param project_id: optional project UUID scope.
        """
        stmt = (
            select(VmSnapshot)
            .join(ManagedVm, VmSnapshot.vm_id == ManagedVm.id)
            .where(ManagedVm.owner_user_id == user_id, VmSnapshot.state != "FAILED")
        )
        if project_id is not None:
            stmt = stmt.where(VmSnapshot.project_id == project_id)

        snaps = list(await self._session.scalars(stmt))
        total = 0
        for snap in snaps:
            mem_mib = int(snap.config.get("memory_mib", 0)) if snap.include_memory else 0
            total += (mem_mib << 20) + (512 << 20)

        return total

    async def _backup_usage(self, user_id: UUID, *, project_id: UUID | None) -> int:
        """
        Sum live backup bytes owned by ``user_id``.

        :param user_id: owner user UUID.
        :param project_id: optional project UUID scope.
        """
        stmt = select(func.coalesce(func.sum(VmBackup.size_bytes), 0)).where(
            VmBackup.owner_user_id == user_id, VmBackup.state != "FAILED"
        )
        if project_id is not None:
            stmt = stmt.where(VmBackup.project_id == project_id)

        return int(await self._session.scalar(stmt) or 0)
