"""
HTTP API routes for global and per-project user resource quotas and self-service usage inspection.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status

from virtbyte_backend.dependencies import (
    current_principal,
    get_user_quota_service,
    platform_admin,
    require_csrf,
    require_project_capability,
    require_project_permission,
)
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.schemas.user_quotas import MyQuotasOverview, UserQuotaStatusView, UserQuotaUpsertRequest
from virtbyte_backend.services.user_quotas import UserQuotaService

__all__ = ["router"]

router = APIRouter(prefix="/api/v1", tags=["user-quotas"])


@router.get("/profile/quotas", response_model=MyQuotasOverview)
async def read_my_quotas(
    principal: Annotated[Principal, Depends(current_principal)],
    quotas: Annotated[UserQuotaService, Depends(get_user_quota_service)],
) -> MyQuotasOverview:
    """
    Return the signed-in caller's configured global/per-project quotas and live consumption.

    :param principal: authenticated caller.
    :param quotas: user quota service.
    :return: The signed-in caller's configured global/per-project quotas and live consumption.
    """
    return await quotas.get_my_quotas(principal.user_id)


@router.get("/identity/users/{user_id}/quotas", response_model=list[UserQuotaStatusView])
async def list_user_quotas(
    user_id: UUID,
    principal: Annotated[Principal, Depends(current_principal)],
    quotas: Annotated[UserQuotaService, Depends(get_user_quota_service)],
) -> list[UserQuotaStatusView]:
    """
    List all global and project-scoped quotas configured for ``user_id``; self or platform admin.

    :param user_id: target user UUID.
    :param principal: signed-in caller.
    :param quotas: user quota service.
    :raises HTTPException: 403 if non-admin caller requests another user's quotas.
    :return: All global and project-scoped quotas configured for ``user_id``; self or platform admin.
    """
    if not principal.platform_admin and principal.user_id != user_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not permitted to view another user's quotas")

    return await quotas.list_user_quotas(user_id)


@router.put(
    "/identity/users/{user_id}/quotas",
    response_model=UserQuotaStatusView,
    dependencies=[Depends(require_csrf)],
)
async def upsert_global_user_quota(
    user_id: UUID,
    body: UserQuotaUpsertRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    quotas: Annotated[UserQuotaService, Depends(get_user_quota_service)],
    project_id: UUID | None = None,
) -> UserQuotaStatusView:
    """
    Create or update a user's global (default) or project-scoped resource quota; platform admins only.

    :param user_id: target user UUID.
    :param body: optional compute/disk/snapshot/backup limits.
    :param principal: acting platform administrator.
    :param quotas: user quota service.
    :param project_id: optional project scope (omitted configures the user's global quota).
    """
    return await quotas.upsert_quota(user_id, project_id, body, actor=principal.actor)


@router.delete(
    "/identity/users/{user_id}/quotas",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def delete_global_user_quota(
    user_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    quotas: Annotated[UserQuotaService, Depends(get_user_quota_service)],
    project_id: UUID | None = None,
) -> None:
    """
    Remove a user's global or project-scoped quota override; platform admins only.

    :param user_id: target user UUID.
    :param principal: acting platform administrator.
    :param quotas: user quota service.
    :param project_id: optional project scope.
    """
    await quotas.delete_quota(user_id, project_id, actor=principal.actor)


@router.get("/projects/{project_id}/user-quotas", response_model=list[UserQuotaStatusView])
async def list_project_user_quotas(
    project_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.VIEW))],
    quotas: Annotated[UserQuotaService, Depends(get_user_quota_service)],
) -> list[UserQuotaStatusView]:
    """
    List per-user quota entries configured inside ``project_id`` (filtered to self unless holding ``tenancy.manage``).

    :param project_id: owning project UUID.
    :param principal: signed-in caller.
    :param quotas: user quota service.
    :return: The list of per-user quota entries configured inside ``project_id`` (filtered to self unless
        holding ``tenancy.manage``).
    """
    can_manage = principal.has_project_capability(project_id, "tenancy.manage")
    filter_user = None if can_manage else principal.user_id
    return await quotas.list_project_quotas(project_id, only_user_id=filter_user)


@router.put(
    "/projects/{project_id}/user-quotas/{user_id}",
    response_model=UserQuotaStatusView,
    dependencies=[Depends(require_csrf)],
)
async def upsert_project_user_quota(
    project_id: UUID,
    user_id: UUID,
    body: UserQuotaUpsertRequest,
    principal: Annotated[Principal, Depends(require_project_capability("tenancy.manage"))],
    quotas: Annotated[UserQuotaService, Depends(get_user_quota_service)],
) -> UserQuotaStatusView:
    """
    Set or update a user's quota inside ``project_id``; requires ``tenancy.manage``.

    :param project_id: target project UUID.
    :param user_id: target user UUID.
    :param body: optional compute/disk/snapshot/backup limits.
    :param principal: authenticated caller holding ``tenancy.manage``.
    :param quotas: user quota service.
    """
    return await quotas.upsert_quota(user_id, project_id, body, actor=principal.actor)


@router.delete(
    "/projects/{project_id}/user-quotas/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf)],
)
async def delete_project_user_quota(
    project_id: UUID,
    user_id: UUID,
    principal: Annotated[Principal, Depends(require_project_capability("tenancy.manage"))],
    quotas: Annotated[UserQuotaService, Depends(get_user_quota_service)],
) -> None:
    """
    Remove a user's quota override inside ``project_id``; requires ``tenancy.manage``.

    :param project_id: target project UUID.
    :param user_id: target user UUID.
    :param principal: authenticated caller holding ``tenancy.manage``.
    :param quotas: user quota service.
    """
    await quotas.delete_quota(user_id, project_id, actor=principal.actor)
