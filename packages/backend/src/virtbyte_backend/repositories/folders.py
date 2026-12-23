"""
Repository queries and mutations for nested vSphere inventory folders and item memberships.
"""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.bulk_vm import effective_power
from virtbyte_backend.errors import DuplicateError
from virtbyte_backend.models import DiscoveredVm, FolderItem, InventoryFolder, ManagedVm, Vapp, VmTemplate

__all__ = ["FolderRepository"]


class FolderRepository:
    """
    Persistence layer for ``inventory_folders`` and ``folder_items``.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Bind request-scoped async database session.

        :param session: active database session.
        """
        self._session = session

    async def list_folders(self, project_id: UUID) -> list[InventoryFolder]:
        """
        List all folders in ``project_id`` ordered by name.

        :param project_id: project UUID.
        :return: All folders in ``project_id`` ordered by name.
        """
        statement = (
            select(InventoryFolder)
            .where(InventoryFolder.project_id == project_id)
            .order_by(func.lower(InventoryFolder.name))
        )
        return list((await self._session.scalars(statement)).all())

    async def get_folder(self, project_id: UUID, folder_id: UUID) -> InventoryFolder | None:
        """
        Return one folder in ``project_id``, or ``None``.

        :param project_id: project UUID.
        :param folder_id: folder UUID.
        :return: One folder in ``project_id``, or ``None``.
        """
        statement = select(InventoryFolder).where(
            InventoryFolder.project_id == project_id, InventoryFolder.id == folder_id
        )
        return await self._session.scalar(statement)

    async def add_folder(self, folder: InventoryFolder) -> None:
        """
        Insert a new ``InventoryFolder``, raising ``DuplicateError`` on sibling name conflict.

        :param folder: new ORM instance.
        """
        self._session.add(folder)
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError(folder.name) from error

    async def flush(self) -> None:
        """
        Flush pending folder mutations to catch uniqueness violations.
        """
        try:
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError("a folder with that name already exists at the destination") from error

    async def delete_folder(self, folder: InventoryFolder) -> None:
        """
        Delete an inventory folder and cascade-delete child folders and item placements.

        :param folder: folder ORM instance.
        """
        await self._session.delete(folder)
        await self._session.flush()

    async def list_items(self, project_id: UUID) -> list[FolderItem]:
        """
        List all folder item assignments in ``project_id``.

        :param project_id: project UUID.
        :return: All folder item assignments in ``project_id``.
        """
        statement = select(FolderItem).where(FolderItem.project_id == project_id)
        return list((await self._session.scalars(statement)).all())

    async def find_item(self, project_id: UUID, resource_kind: str, resource_id: UUID) -> FolderItem | None:
        """
        Look up an existing placement entry for ``(resource_kind, resource_id)``.

        :param project_id: project UUID.
        :param resource_kind: resource kind string.
        :param resource_id: resource UUID.
        """
        statement = select(FolderItem).where(
            FolderItem.project_id == project_id,
            FolderItem.resource_kind == resource_kind,
            FolderItem.resource_id == resource_id,
        )
        return await self._session.scalar(statement)

    async def upsert_item(self, project_id: UUID, folder_id: UUID, resource_kind: str, resource_id: UUID) -> FolderItem:
        """
        Place ``(resource_kind, resource_id)`` into ``folder_id``, moving it from any prior folder.

        :param project_id: project UUID.
        :param folder_id: destination folder UUID.
        :param resource_kind: resource kind string.
        :param resource_id: resource UUID.
        """
        existing = await self.find_item(project_id, resource_kind, resource_id)
        if existing is not None:
            existing.folder_id = folder_id
            await self._session.flush()
            return existing

        item = FolderItem(
            project_id=project_id,
            folder_id=folder_id,
            resource_kind=resource_kind,
            resource_id=resource_id,
        )
        self._session.add(item)
        await self._session.flush()
        return item

    async def remove_item(self, item: FolderItem) -> None:
        """
        Remove a resource from its folder back to the project root.

        :param item: folder item ORM row.
        """
        await self._session.delete(item)
        await self._session.flush()

    async def resource_exists(
        self, project_id: UUID, resource_kind: str, resource_id: UUID
    ) -> tuple[bool, UUID | None]:
        """
        Verify target resource exists in ``project_id`` and return ``(exists, owner_user_id)``.

        :param project_id: project UUID.
        :param resource_kind: resource kind (``vm``, ``template``, ``vapp``).
        :param resource_id: target resource UUID.
        """
        if resource_kind == "vm":
            vm = await self._session.scalar(
                select(ManagedVm).where(
                    ManagedVm.project_id == project_id, ManagedVm.id == resource_id, ManagedVm.deleted_at.is_(None)
                )
            )
            return (vm is not None, vm.owner_user_id if vm is not None else None)

        if resource_kind == "template":
            tpl = await self._session.scalar(
                select(VmTemplate).where(VmTemplate.project_id == project_id, VmTemplate.id == resource_id)
            )
            return (tpl is not None, tpl.owner_user_id if tpl is not None else None)

        vapp = await self._session.scalar(select(Vapp).where(Vapp.project_id == project_id, Vapp.id == resource_id))
        return (vapp is not None, vapp.owner_user_id if vapp is not None else None)

    async def vms_in_folders(self, project_id: UUID, folder_ids: set[UUID]) -> list[tuple[ManagedVm, str]]:
        """
        Return active project inventory entries and their last observed power state.

        :param project_id: project UUID.
        :param folder_ids: set of folder UUIDs.
        :return: Active project inventory entries and their last observed power state.
        """
        if not folder_ids:
            return []

        observed = (DiscoveredVm.node_id == ManagedVm.node_id) & (DiscoveredVm.domain_uuid == ManagedVm.libvirt_uuid)
        statement = (
            select(ManagedVm, DiscoveredVm.state)
            .outerjoin(DiscoveredVm, observed)
            .join(FolderItem, (FolderItem.resource_kind == "vm") & (FolderItem.resource_id == ManagedVm.id))
            .where(
                ManagedVm.project_id == project_id,
                ManagedVm.deleted_at.is_(None),
                FolderItem.project_id == project_id,
                FolderItem.folder_id.in_(folder_ids),
            )
            .order_by(func.lower(func.coalesce(ManagedVm.display_name, ManagedVm.name)))
        )
        rows = (await self._session.execute(statement)).all()
        return [(vm, effective_power(state, vm.desired_power)) for vm, state in rows]
