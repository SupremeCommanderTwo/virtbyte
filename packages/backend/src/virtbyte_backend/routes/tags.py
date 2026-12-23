"""
HTTP API routes for vSphere-style tag categories, tags, resource assignments, and bulk VM actions.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, status

from virtbyte_backend.dependencies import (
    get_engine_wake,
    get_project_service,
    get_request_id,
    get_tag_service,
    require_csrf,
    require_project_permission,
)
from virtbyte_backend.dependencies.services.bulk_vm import get_bulk_executor
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.vsphere import (
    BulkTagVmActionRequest,
    BulkTagVmActionResult,
    TagAssignmentCreate,
    TagAssignmentView,
    TagCategoryCreate,
    TagCategoryView,
    TagCreate,
    TagView,
)
from virtbyte_backend.services.projects import ProjectService
from virtbyte_backend.services.tags import TagService
from virtbyte_backend.services.vm_dispatch import BulkVmExecutor, BulkVmTarget

__all__ = ["router"]

router = APIRouter(prefix="/api/v1/projects/{project_id}/tags", tags=["tags"])

type IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@router.get(
    "/categories",
    response_model=list[TagCategoryView],
    dependencies=[Depends(require_project_permission(Permission.VIEW))],
)
async def list_tag_categories(
    project_id: UUID,
    tags: Annotated[TagService, Depends(get_tag_service)],
) -> list[TagCategoryView]:
    """
    List global and project tag categories with nested tags and assignment counts.

    :param project_id: project UUID.
    :param tags: tag service.
    :return: The list of global and project tag categories with nested tags and assignment counts.
    """
    return await tags.list_categories(project_id)


@router.post(
    "/categories",
    response_model=TagCategoryView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def create_tag_category(
    project_id: UUID,
    body: TagCategoryCreate,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    tags: Annotated[TagService, Depends(get_tag_service)],
) -> TagCategoryView:
    """
    Create a vSphere tag category defining cardinality and allowed object types.

    :param project_id: project UUID.
    :param body: category parameters.
    :param principal: authenticated caller holding ``vm.operate`` (or platform admin for global scope).
    :param tags: tag service.
    """
    return await tags.create_category(
        project_id, body, is_platform_admin=principal.platform_admin, actor=principal.actor
    )


@router.delete(
    "/categories/{category_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)]
)
async def delete_tag_category(
    project_id: UUID,
    category_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    tags: Annotated[TagService, Depends(get_tag_service)],
) -> None:
    """
    Delete a tag category and all of its child tags and assignments.

    :param project_id: project UUID.
    :param category_id: tag category UUID.
    :param principal: authenticated caller.
    :param tags: tag service.
    """
    await tags.delete_category(
        project_id, category_id, is_platform_admin=principal.platform_admin, actor=principal.actor
    )


@router.post(
    "/categories/{category_id}/tags",
    response_model=TagView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def create_tag(
    project_id: UUID,
    category_id: UUID,
    body: TagCreate,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    tags: Annotated[TagService, Depends(get_tag_service)],
) -> TagView:
    """
    Create a tag inside ``category_id``.

    :param project_id: project UUID.
    :param category_id: parent tag category UUID.
    :param body: tag attributes.
    :param principal: authenticated caller.
    :param tags: tag service.
    """
    return await tags.create_tag(project_id, category_id, body, principal=principal)


@router.delete("/{tag_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)])
async def delete_tag(
    project_id: UUID,
    tag_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    tags: Annotated[TagService, Depends(get_tag_service)],
) -> None:
    """
    Delete a tag and detach all of its resource assignments.

    :param project_id: project UUID.
    :param tag_id: tag UUID.
    :param principal: authenticated caller.
    :param tags: tag service.
    """
    await tags.delete_tag(project_id, tag_id, is_platform_admin=principal.platform_admin, actor=principal.actor)


@router.get(
    "/assignments",
    response_model=list[TagAssignmentView],
    dependencies=[Depends(require_project_permission(Permission.VIEW))],
)
async def list_tag_assignments(
    project_id: UUID,
    tags: Annotated[TagService, Depends(get_tag_service)],
    resource_kind: str | None = Query(None, max_length=32),
    resource_id: UUID | None = None,
    tag_id: UUID | None = None,
) -> list[TagAssignmentView]:
    """
    List tag assignments visible in ``project_id``.

    :param project_id: project UUID.
    :param tags: tag service.
    :param resource_kind: optional resource kind filter.
    :param resource_id: optional resource UUID filter.
    :param tag_id: optional tag UUID filter.
    :return: The list of tag assignments visible in ``project_id``.
    """
    return await tags.list_assignments(project_id, resource_kind=resource_kind, resource_id=resource_id, tag_id=tag_id)


@router.post(
    "/assignments",
    response_model=TagAssignmentView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def assign_tag(
    project_id: UUID,
    body: TagAssignmentCreate,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    projects: Annotated[ProjectService, Depends(get_project_service)],
    tags: Annotated[TagService, Depends(get_tag_service)],
) -> TagAssignmentView:
    """
    Attach a tag to a VM, vApp, disk, node, pool, or network.

    :param project_id: project UUID.
    :param body: assignment request payload.
    :param principal: authenticated caller.
    :param projects: project RBAC helper.
    :param tags: tag service.
    """
    return await tags.assign_tag(project_id, body, principal=principal, projects=projects)


@router.delete(
    "/assignments/{assignment_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)]
)
async def unassign_tag(
    project_id: UUID,
    assignment_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    tags: Annotated[TagService, Depends(get_tag_service)],
) -> None:
    """
    Detach a tag assignment.

    :param project_id: project UUID.
    :param assignment_id: tag assignment UUID.
    :param principal: authenticated caller.
    :param tags: tag service.
    """
    await tags.unassign_tag(project_id, assignment_id, actor=principal.actor)


@router.post("/{tag_id}/bulk-vm-action", response_model=BulkTagVmActionResult, dependencies=[Depends(require_csrf)])
async def bulk_tag_vm_action(
    project_id: UUID,
    tag_id: UUID,
    body: BulkTagVmActionRequest,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    tags: Annotated[TagService, Depends(get_tag_service)],
    executor: Annotated[BulkVmExecutor, Depends(get_bulk_executor)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> BulkTagVmActionResult:
    """
    Queue a bulk start, shutdown, force-stop, or snapshot operation on all project VMs with ``tag_id``.

    :param project_id: project UUID.
    :param tag_id: target tag UUID.
    :param body: bulk operation parameters.
    :param principal: authenticated caller.
    :param tags: tag service.
    :param executor: bulk VM admission.
    :param request_id: HTTP correlation ID.
    :param key: ``Idempotency-Key`` prefix.
    :param wake: wakes the task engine for every queued task.
    """
    result, accepted_tasks = await tags.bulk_vm_action(
        BulkVmTarget(project_id, tag_id, principal, OperationContext(principal.actor, request_id, key)),
        body,
        executor=executor,
    )
    for accepted in accepted_tasks:
        wake(accepted)

    return result
