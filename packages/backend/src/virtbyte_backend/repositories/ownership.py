"""
Queries and updates for project resource ownership, project membership rosters, and object ACL permissions.
"""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import (
    BackupSchedule,
    CustomRole,
    IdentityUser,
    ImageVersion,
    IpAllocation,
    IsoImage,
    ManagedVm,
    NetworkPort,
    ObjectPermission,
    ProjectMembership,
    SecurityGroup,
    VirtualDisk,
    VmBackup,
    VmTemplate,
)

__all__ = ["OWNED_RESOURCE_MODELS", "OwnershipRepository"]


type OwnedResourceModel = (
    ManagedVm | VirtualDisk | IpAllocation | SecurityGroup | VmTemplate | ImageVersion | IsoImage | VmBackup
)


OWNED_RESOURCE_MODELS: dict[str, type[OwnedResourceModel]] = {
    "vm": ManagedVm,
    "disk": VirtualDisk,
    "ip_allocation": IpAllocation,
    "security_group": SecurityGroup,
    "template": VmTemplate,
    "image": ImageVersion,
    "iso": IsoImage,
    "backup": VmBackup,
}


class OwnershipRepository:
    """
    Encapsulates queries for resource ``owner_user_id`` metadata, ACL permissions, and ownership transfer.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Bind the repository to a request-scoped database session.

        :param session: SQLAlchemy async session.
        """
        self._session = session

    async def owner_display_names(self, user_ids: Sequence[UUID | None]) -> dict[UUID, str]:
        """
        Batch-resolve user UUIDs to display names for resource views.

        :param user_ids: iterable of optional owner user UUIDs.
        """
        unique_ids = {uid for uid in user_ids if uid is not None}
        if not unique_ids:
            return {}

        stmt = select(IdentityUser.id, IdentityUser.display_name).where(IdentityUser.id.in_(unique_ids))
        rows = (await self._session.execute(stmt)).all()
        return {row[0]: row[1] for row in rows}

    async def resource_owner(self, project_id: UUID, resource_kind: str, resource_id: UUID) -> tuple[bool, UUID | None]:
        """
        Look up whether ``(resource_kind, resource_id)`` exists in ``project_id`` and its ``owner_user_id``.

        :param project_id: project UUID.
        :param resource_kind: ACL resource kind string.
        :param resource_id: resource UUID.
        :return: tuple ``(exists, owner_user_id)``.
        """
        model: type[OwnedResourceModel] | None = OWNED_RESOURCE_MODELS.get(resource_kind)
        if model is None:
            return True, None

        stmt = select(model.owner_user_id).where(model.project_id == project_id, model.id == resource_id)
        row = (await self._session.execute(stmt)).first()
        if row is None:
            return False, None

        return True, row[0]

    async def user_object_acl_permissions(
        self,
        user_id: UUID | None,
        project_id: UUID,
        resource_kind: str,
        resource_id: UUID,
    ) -> tuple[list[str], list[str]]:
        """
        Collect custom-role and direct per-object ACL permissions for ``user_id`` in one query.

        :param user_id: user UUID, or ``None``.
        :param project_id: owning project UUID.
        :param resource_kind: ACL resource kind.
        :param resource_id: resource UUID.
        """
        if user_id is None:
            return [], []

        stmt = (
            select(ObjectPermission, CustomRole.permissions)
            .outerjoin(CustomRole, CustomRole.id == ObjectPermission.role_id)
            .where(
                ObjectPermission.project_id == project_id,
                ObjectPermission.subject_user_id == user_id,
                ObjectPermission.resource_kind == resource_kind,
                ObjectPermission.resource_id == resource_id,
            )
        )
        rows = (await self._session.execute(stmt)).all()
        custom_perms: list[str] = []
        direct_perms: list[str] = []
        for entry, role_perms in rows:
            direct_perms.extend(entry.permissions or [])
            if role_perms:
                custom_perms.extend(role_perms)

        return custom_perms, direct_perms

    async def visible_acl_resource_ids(self, project_id: UUID, user_id: UUID, resource_kind: str) -> set[UUID]:
        """
        Return IDs of ``resource_kind`` explicitly shared with ``user_id`` inside ``project_id``.

        :param project_id: owning project UUID.
        :param user_id: subject user UUID.
        :param resource_kind: ACL resource kind.
        :return: IDs of ``resource_kind`` explicitly shared with ``user_id`` inside ``project_id``.
        """
        stmt = select(ObjectPermission.resource_id).where(
            ObjectPermission.project_id == project_id,
            ObjectPermission.subject_user_id == user_id,
            ObjectPermission.resource_kind == resource_kind,
        )
        return set((await self._session.scalars(stmt)).all())

    async def transfer_owner(
        self,
        project_id: UUID,
        resource_kind: str,
        resource_id: UUID,
        new_owner_user_id: UUID | None,
    ) -> bool:
        """
        Transfer resource ownership (and linked child resources for a VM) to ``new_owner_user_id``.

        :param project_id: owning project UUID.
        :param resource_kind: resource kind key from ``OWNED_RESOURCE_MODELS``.
        :param resource_id: target resource UUID.
        :param new_owner_user_id: destination user UUID, or ``None`` to clear ownership.
        :return: ``True`` if the resource existed in ``project_id``.
        """
        model: type[OwnedResourceModel] | None = OWNED_RESOURCE_MODELS.get(resource_kind)
        if model is None:
            return False

        stmt = (
            update(model)
            .where(model.project_id == project_id, model.id == resource_id)
            .values(owner_user_id=new_owner_user_id)
            .returning(model.id)
        )
        updated = (await self._session.execute(stmt)).first()
        if updated is None:
            return False

        if resource_kind == "vm":
            await self._cascade_vm_owner(project_id, resource_id, new_owner_user_id)

        return True

    async def list_project_members(self, project_id: UUID) -> list[tuple[ProjectMembership, IdentityUser]]:
        """
        Return all user memberships in ``project_id`` joined with user account metadata.

        :param project_id: project UUID.
        :return: All user memberships in ``project_id`` joined with user account metadata.
        """
        stmt = (
            select(ProjectMembership, IdentityUser)
            .join(IdentityUser, IdentityUser.id == ProjectMembership.user_id)
            .where(ProjectMembership.project_id == project_id)
            .order_by(IdentityUser.display_name, IdentityUser.created_at)
        )
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1]) for row in rows]

    async def role_map(self) -> dict[UUID, CustomRole]:
        """
        Return all ``CustomRole`` definitions keyed by UUID.

        :return: All ``CustomRole`` definitions keyed by UUID.
        """
        rows = (await self._session.scalars(select(CustomRole))).all()
        return {row.id: row for row in rows}

    async def user_exists(self, user_id: UUID) -> bool:
        """
        Return ``True`` when an ``IdentityUser`` row exists for ``user_id``.

        :param user_id: user UUID.
        :return: ``True`` when an ``IdentityUser`` row exists for ``user_id``.
        """
        return await self._session.get(IdentityUser, user_id) is not None

    async def _cascade_vm_owner(self, project_id: UUID, vm_id: UUID, new_owner_user_id: UUID | None) -> None:
        """
        Propagate VM ownership transfer to disks, ports, backups, schedules, and bound IPs.

        :param project_id: project UUID.
        :param vm_id: transferred VM UUID.
        :param new_owner_user_id: destination owner UUID, or ``None``.
        """
        await self._session.execute(
            update(VirtualDisk)
            .where(VirtualDisk.project_id == project_id, VirtualDisk.vm_id == vm_id)
            .values(owner_user_id=new_owner_user_id)
        )
        await self._session.execute(
            update(NetworkPort)
            .where(NetworkPort.project_id == project_id, NetworkPort.vm_id == vm_id)
            .values(owner_user_id=new_owner_user_id)
        )
        await self._session.execute(
            update(VmBackup)
            .where(VmBackup.project_id == project_id, VmBackup.vm_id == vm_id)
            .values(owner_user_id=new_owner_user_id)
        )
        await self._session.execute(
            update(BackupSchedule)
            .where(BackupSchedule.project_id == project_id, BackupSchedule.vm_id == vm_id)
            .values(owner_user_id=new_owner_user_id)
        )
        await self._session.execute(
            update(IpAllocation)
            .where(
                IpAllocation.project_id == project_id,
                or_(IpAllocation.vm_id == vm_id, IpAllocation.bound_vm_id == vm_id),
            )
            .values(owner_user_id=new_owner_user_id)
        )
