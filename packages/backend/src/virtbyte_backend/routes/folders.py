"""
HTTP API routes for nested vSphere inventory folders, item placement, and subtree VM actions.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, status

from virtbyte_backend.dependencies import (
    get_engine_wake,
    get_folder_service,
    get_project_service,
    get_request_id,
    require_csrf,
    require_project_permission,
)
from virtbyte_backend.dependencies.services.bulk_vm import get_bulk_executor
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.folders import (
    FolderBulkActionRequest,
    FolderBulkActionResult,
    FolderCreate,
    FolderItemAssign,
    FolderItemView,
    FolderResourceKind,
    FolderUpdate,
    FolderView,
    InventoryTreeView,
)
from virtbyte_backend.services.folders import FolderService
from virtbyte_backend.services.projects import ProjectService
from virtbyte_backend.services.vm_dispatch import BulkVmExecutor, BulkVmTarget

__all__ = ["router"]

router = APIRouter(prefix="/api/v1/projects/{project_id}/folders", tags=["folders"])

type IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@router.get(
    "",
    response_model=InventoryTreeView,
    dependencies=[Depends(require_project_permission(Permission.VIEW))],
)
async def get_inventory_tree(
    project_id: UUID,
    folders: Annotated[FolderService, Depends(get_folder_service)],
) -> InventoryTreeView:
    """
    List nested project inventory folders and item placements.

    :param project_id: project UUID.
    :param folders: folder service.
    :return: The list of nested project inventory folders and item placements.
    """
    return await folders.get_tree(project_id)


@router.post("", response_model=FolderView, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)])
async def create_folder(
    project_id: UUID,
    body: FolderCreate,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    folders: Annotated[FolderService, Depends(get_folder_service)],
) -> FolderView:
    """
    Create a project root folder or nested subfolder.

    :param project_id: project UUID.
    :param body: folder creation fields.
    :param principal: authenticated caller holding operate permission.
    :param folders: folder service.
    """
    return await folders.create_folder(project_id, body, actor=principal.actor)


@router.put("/{folder_id}", response_model=FolderView, dependencies=[Depends(require_csrf)])
async def update_folder(
    project_id: UUID,
    folder_id: UUID,
    body: FolderUpdate,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    folders: Annotated[FolderService, Depends(get_folder_service)],
) -> FolderView:
    """
    Rename or reparent an existing inventory folder.

    :param project_id: project UUID.
    :param folder_id: folder UUID.
    :param body: rename/reparent options.
    :param principal: authenticated caller.
    :param folders: folder service.
    """
    return await folders.update_folder(project_id, folder_id, body, actor=principal.actor)


@router.delete("/{folder_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)])
async def delete_folder(
    project_id: UUID,
    folder_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    folders: Annotated[FolderService, Depends(get_folder_service)],
) -> None:
    """
    Delete a folder and its subfolders while keeping VMs and templates intact at project root.

    :param project_id: project UUID.
    :param folder_id: folder UUID.
    :param principal: authenticated caller.
    :param folders: folder service.
    """
    await folders.delete_folder(project_id, folder_id, actor=principal.actor)


@router.post("/items", response_model=FolderItemView, dependencies=[Depends(require_csrf)])
async def place_folder_item(
    project_id: UUID,
    body: FolderItemAssign,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    projects: Annotated[ProjectService, Depends(get_project_service)],
    folders: Annotated[FolderService, Depends(get_folder_service)],
) -> FolderItemView:
    """
    Place or move a VM, template, or vApp into a project folder.

    :param project_id: project UUID.
    :param body: target folder and resource descriptor.
    :param principal: authenticated caller.
    :param projects: project RBAC helper.
    :param folders: folder service.
    """
    return await folders.place_item(project_id, body, principal=principal, projects=projects)


@router.delete(
    "/items/{resource_kind}/{resource_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)]
)
async def remove_folder_item(
    project_id: UUID,
    resource_kind: FolderResourceKind,
    resource_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    folders: Annotated[FolderService, Depends(get_folder_service)],
) -> None:
    """
    Remove a resource from its folder back to project root.

    :param project_id: project UUID.
    :param resource_kind: resource kind.
    :param resource_id: resource UUID.
    :param principal: authenticated caller.
    :param folders: folder service.
    """
    await folders.unplace_item(project_id, resource_kind, resource_id, actor=principal.actor)


@router.post("/{folder_id}/bulk-vm-action", response_model=FolderBulkActionResult, dependencies=[Depends(require_csrf)])
async def bulk_folder_vm_action(
    project_id: UUID,
    folder_id: UUID,
    body: FolderBulkActionRequest,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    folders: Annotated[FolderService, Depends(get_folder_service)],
    executor: Annotated[BulkVmExecutor, Depends(get_bulk_executor)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> FolderBulkActionResult:
    """
    Queue start, shutdown, force-stop, or snapshot across all VMs inside ``folder_id`` and subfolders.

    :param project_id: project UUID.
    :param folder_id: folder UUID.
    :param body: bulk operation parameters.
    :param principal: authenticated caller.
    :param folders: folder service.
    :param executor: bulk VM admission.
    :param request_id: HTTP request correlation ID.
    :param key: ``Idempotency-Key`` prefix.
    :param wake: wakes task engine for each queued task.
    """
    result, accepted = await folders.bulk_vm_action(
        BulkVmTarget(project_id, folder_id, principal, OperationContext(principal.actor, request_id, key)),
        body,
        executor=executor,
    )
    for task in accepted:
        wake(task)

    return result
