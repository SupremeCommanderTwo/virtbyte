"""
The projects HTTP API.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from virtbyte_backend.dependencies import current_principal, get_project_service, platform_admin, require_csrf
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.schemas.pagination import ProjectPageParams
from virtbyte_backend.schemas.projects import (
    ProjectCreate,
    ProjectMemberUpdate,
    ProjectMemberView,
    ProjectPage,
    ProjectView,
    ResourceOwnershipTransfer,
    ResourceOwnershipView,
)
from virtbyte_backend.services.projects import ProjectService

__all__ = ["router"]


router = APIRouter(prefix="/api/v1/projects", tags=["projects"])


@router.get("")
async def list_projects(
    page: Annotated[ProjectPageParams, Depends()],
    principal: Annotated[Principal, Depends(current_principal)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
) -> ProjectPage:
    """
    List the projects the caller may see, a page at a time.

    :param page: cursor and requested page size.
    :param principal: the signed-in caller.
    :param projects: the project service.
    :return: The projects the caller may see, a page at a time.
    """
    return await projects.list_visible(principal, page=page)


@router.get("/{project_id}")
async def get_project(
    project_id: UUID,
    principal: Annotated[Principal, Depends(current_principal)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
) -> ProjectView:
    """
    Return one project; an invisible project looks the same as a missing one.

    :param project_id: the project.
    :param principal: the signed-in caller.
    :param projects: the project service.
    :return: One project; an invisible project looks the same as a missing one.
    """
    return await projects.get_visible(principal, project_id)


@router.post("", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)])
async def create_project(
    body: ProjectCreate,
    principal: Annotated[Principal, Depends(platform_admin)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
) -> ProjectView:
    """
    Create a project; only platform admins may.

    :param body: the new project's attributes.
    :param principal: the caller, who must be a platform admin.
    :param projects: the project service.
    :raises HTTPException: 403 if the caller is not a platform admin.
    """
    return await projects.create(principal, body)


@router.get("/{project_id}/members")
async def list_project_members(
    project_id: UUID,
    principal: Annotated[Principal, Depends(current_principal)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
) -> list[ProjectMemberView]:
    """
    List all members, their built-in roles, resource scopes, and custom roles inside ``project_id``.

    :param project_id: the project.
    :param principal: the signed-in caller.
    :param projects: the project service.
    :return: All members, their built-in roles, resource scopes, and custom roles inside ``project_id``.
    """
    return await projects.list_members(principal, project_id)


@router.put("/{project_id}/members/{user_id}", dependencies=[Depends(require_csrf)])
async def set_project_member(
    project_id: UUID,
    user_id: UUID,
    body: ProjectMemberUpdate,
    principal: Annotated[Principal, Depends(current_principal)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
) -> ProjectMemberView:
    """
    Assign or update a user's project role, resource visibility scope (``all`` or ``own``), and custom role.

    :param project_id: the project.
    :param user_id: target user UUID.
    :param body: desired role, scope, and optional custom role ID.
    :param principal: acting platform admin or project admin.
    :param projects: the project service.
    """
    return await projects.update_member(principal, project_id, user_id, body)


@router.delete(
    "/{project_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)]
)
async def remove_project_member(
    project_id: UUID,
    user_id: UUID,
    principal: Annotated[Principal, Depends(current_principal)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
) -> None:
    """
    Remove a user's membership from ``project_id``; platform admins and project admins only.

    :param project_id: the project.
    :param user_id: target user UUID.
    :param principal: acting platform admin or project admin.
    :param projects: the project service.
    """
    await projects.remove_member(principal, project_id, user_id)


@router.post("/{project_id}/ownership", dependencies=[Depends(require_csrf)])
async def transfer_resource_ownership(
    project_id: UUID,
    body: ResourceOwnershipTransfer,
    principal: Annotated[Principal, Depends(current_principal)],
    projects: Annotated[ProjectService, Depends(get_project_service)],
) -> ResourceOwnershipView:
    """
    Transfer ownership of a VM, disk, IP allocation, security group, template, image, ISO, or backup.

    :param project_id: the project.
    :param body: target resource and new owner user UUID.
    :param principal: acting admin or current resource owner.
    :param projects: the project service.
    """
    return await projects.transfer_ownership(principal, project_id, body)
