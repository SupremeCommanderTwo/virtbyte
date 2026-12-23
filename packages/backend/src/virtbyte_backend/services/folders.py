"""
Application service for nested vSphere inventory folders, tree placements, and subtree VM actions.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.folders import descendant_folder_ids, folder_path_map, validate_folder_move
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.resource_access import ResourcePermission, ResourceRef
from virtbyte_backend.errors import DuplicateError, ExtensionConflictError, InvalidRequestError
from virtbyte_backend.models import InventoryFolder
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.folders import FolderRepository
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.folders import (
    FolderBulkActionRequest,
    FolderBulkActionResult,
    FolderCreate,
    FolderItemAssign,
    FolderItemView,
    FolderUpdate,
    FolderView,
    InventoryTreeView,
)
from virtbyte_backend.services.projects import ProjectService
from virtbyte_backend.services.vm_dispatch import BulkVmExecution, BulkVmExecutor, BulkVmItem, BulkVmTarget

__all__ = ["FolderService"]


class FolderService:
    """
    Manages hierarchical folders, VM/template/vApp placements, and recursive folder bulk operations.
    """

    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        """
        Initialise repository and clock bindings on the active session.

        :param session: active async database session.
        :param clock: UTC clock provider.
        """
        self._clock = clock
        self._folders = FolderRepository(session)
        self._audit = AuditRepository(session)

    async def get_tree(self, project_id: UUID) -> InventoryTreeView:
        """
        Return all project folders with computed breadcrumb paths and item placements.

        :param project_id: project UUID.
        :return: All project folders with computed breadcrumb paths and item placements.
        """
        folders = await self._folders.list_folders(project_id)
        items = await self._folders.list_items(project_id)
        paths = folder_path_map([(f.id, f.parent_id, f.name) for f in folders])
        views = sorted((FolderView.of(f, paths[f.id]) for f in folders), key=lambda f: f.path.lower())
        return InventoryTreeView(folders=views, items=[FolderItemView.of(item) for item in items])

    async def create_folder(self, project_id: UUID, body: FolderCreate, *, actor: str) -> FolderView:
        """
        Create a root folder or nested child folder inside ``project_id``.

        :param project_id: project UUID.
        :param body: folder creation fields.
        :param actor: acting user label.
        """
        parent_missing = (
            body.parent_id is not None and await self._folders.get_folder(project_id, body.parent_id) is None
        )
        if parent_missing:
            raise InvalidRequestError("parent folder not found in this project")

        folder = InventoryFolder(
            project_id=project_id,
            parent_id=body.parent_id,
            name=body.name.strip(),
            kind=body.kind,
        )
        try:
            await self._folders.add_folder(folder)
        except DuplicateError as error:
            raise ExtensionConflictError(f"folder '{folder.name}' already exists in this parent") from error

        self._audit.identity_event(actor=actor, action="folder.create", project_id=project_id)
        all_folders = await self._folders.list_folders(project_id)
        paths = folder_path_map([(f.id, f.parent_id, f.name) for f in all_folders])
        return FolderView.of(folder, paths[folder.id])

    async def update_folder(self, project_id: UUID, folder_id: UUID, body: FolderUpdate, *, actor: str) -> FolderView:
        """
        Rename or reparent a folder, enforcing hierarchy cycle prevention.

        :param project_id: project UUID.
        :param folder_id: folder UUID to update.
        :param body: rename / move fields.
        :param actor: acting user label.
        """
        all_folders = await self._folders.list_folders(project_id)
        by_id = {f.id: f for f in all_folders}
        folder = by_id.get(folder_id)
        if folder is None:
            raise InvalidRequestError("folder not found")

        if body.name is not None:
            folder.name = body.name.strip()

        if body.move_to_root or body.parent_id is not None:
            target_parent = None if body.move_to_root else body.parent_id
            parent_map = {f.id: f.parent_id for f in all_folders}
            try:
                validate_folder_move(folder_id, target_parent, parent_map)
            except ValueError as error:
                raise InvalidRequestError(str(error)) from error

            folder.parent_id = target_parent

        try:
            await self._folders.flush()
        except DuplicateError as error:
            raise ExtensionConflictError(f"folder '{folder.name}' already exists in destination") from error

        self._audit.identity_event(actor=actor, action="folder.update", project_id=project_id)
        paths = folder_path_map([(f.id, f.parent_id, f.name) for f in by_id.values()])
        return FolderView.of(folder, paths[folder.id])

    async def delete_folder(self, project_id: UUID, folder_id: UUID, *, actor: str) -> None:
        """
        Delete an inventory folder and any nested subfolders without deleting underlying VMs.

        :param project_id: project UUID.
        :param folder_id: folder UUID.
        :param actor: acting user label.
        """
        folder = await self._folders.get_folder(project_id, folder_id)
        if folder is None:
            raise InvalidRequestError("folder not found")

        await self._folders.delete_folder(folder)
        self._audit.identity_event(actor=actor, action="folder.delete", project_id=project_id)

    async def place_item(
        self, project_id: UUID, body: FolderItemAssign, *, principal: Principal, projects: ProjectService
    ) -> FolderItemView:
        """
        Move or assign a VM, template, or vApp into ``body.folder_id``.

        :param project_id: project UUID.
        :param body: resource placement details.
        :param principal: authenticated caller.
        :param projects: project RBAC helper.
        """
        if await self._folders.get_folder(project_id, body.folder_id) is None:
            raise InvalidRequestError("target folder not found in this project")

        exists, owner_id = await self._folders.resource_exists(project_id, body.resource_kind, body.resource_id)
        if not exists:
            raise InvalidRequestError(f"{body.resource_kind} not found in this project")

        if body.resource_kind == "vm":
            await projects.require_resource_permission(
                principal,
                ResourceRef(project_id, "vm", body.resource_id),
                ResourcePermission("vm.operate", owner_user_id=owner_id, owner_known=True, missing_as_forbidden=True),
            )

        item = await self._folders.upsert_item(project_id, body.folder_id, body.resource_kind, body.resource_id)
        self._audit.identity_event(
            actor=principal.actor, action="folder.item.place", user_id=principal.user_id, project_id=project_id
        )
        return FolderItemView.of(item)

    async def unplace_item(self, project_id: UUID, resource_kind: str, resource_id: UUID, *, actor: str) -> None:
        """
        Remove a resource from its folder back to the project root.

        :param project_id: project UUID.
        :param resource_kind: resource kind (``vm``, ``template``, or ``vapp``).
        :param resource_id: resource UUID.
        :param actor: acting user label.
        """
        item = await self._folders.find_item(project_id, resource_kind, resource_id)
        if item is not None:
            await self._folders.remove_item(item)
            self._audit.identity_event(actor=actor, action="folder.item.remove", project_id=project_id)

    async def bulk_vm_action(
        self,
        target: BulkVmTarget,
        body: FolderBulkActionRequest,
        *,
        executor: BulkVmExecutor,
    ) -> tuple[FolderBulkActionResult, list[TaskAccepted]]:
        """
        Execute a bulk power or snapshot action across every VM inside ``folder_id`` and its subfolders.

        :param target: group identity and authenticated request.
        :param body: bulk operation options.
        :param executor: bulk VM admission.

        """
        project_id = target.project_id
        folder_id = target.id

        all_folders = await self._folders.list_folders(project_id)
        if folder_id not in {f.id for f in all_folders}:
            raise InvalidRequestError("folder not found")

        paths = folder_path_map([(f.id, f.parent_id, f.name) for f in all_folders])
        subtree_ids = descendant_folder_ids(folder_id, {f.id: f.parent_id for f in all_folders})
        vms = await self._folders.vms_in_folders(project_id, subtree_ids)
        items = [
            BulkVmItem(
                vm,
                observed_state=state,
                operation=body.operation,
                snapshot_description=f"Folder {paths[folder_id]} snapshot",
                key=f"{target.context.key}:{folder_id}:{vm.id}",
            )
            for vm, state in vms
        ]

        queued, skipped = await executor.execute(
            project_id,
            items,
            BulkVmExecution(
                principal=target.principal,
                audit=target.context,
                now=self._clock(),
                reason=body.reason,
                snapshot_prefix=body.snapshot_name_prefix,
            ),
        )

        res = FolderBulkActionResult(
            folder_id=folder_id,
            folder_path=paths[folder_id],
            operation=body.operation,
            requested_count=len(vms),
            queued=queued,
            skipped=skipped,
        )
        return res, queued
