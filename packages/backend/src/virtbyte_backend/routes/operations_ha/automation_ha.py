"""
HTTP routes for scheduled automation tasks, resource profiles, API tokens, and control-plane HA.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from virtbyte_backend.dependencies import (
    current_principal,
    get_automation_service,
    get_ha_service,
    platform_admin,
    require_csrf,
    require_project_capability,
    require_project_permission,
)
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.schemas.operations_ha import (
    ApiTokenCreate,
    ApiTokenCreatedView,
    ApiTokenView,
    HaClusterStatusView,
    ResourceProfileCreate,
    ResourceProfileView,
    ScheduledTaskCreate,
    ScheduledTaskRunResult,
    ScheduledTaskView,
)
from virtbyte_backend.services.operations_ha import AutomationService, ClusterHaService

__all__ = ["automation_router", "ha_router"]

automation_router = APIRouter(prefix="/api/v1/automation", tags=["automation"])
ha_router = APIRouter(prefix="/api/v1/cluster/ha", tags=["ha"])


@automation_router.get(
    "/projects/{project_id}/schedules", dependencies=[Depends(require_project_permission(Permission.VIEW))]
)
async def list_scheduled_tasks(
    project_id: UUID,
    auto: Annotated[AutomationService, Depends(get_automation_service)],
) -> list[ScheduledTaskView]:
    """
    List recurring automation schedules in a project.

    :param project_id: project UUID.
    :param auto: automation service.
    :return: The list of recurring automation schedules in a project.
    """
    return await auto.list_schedules(project_id)


@automation_router.post(
    "/projects/{project_id}/schedules", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)]
)
async def create_scheduled_task(
    project_id: UUID,
    body: ScheduledTaskCreate,
    principal: Annotated[Principal, Depends(require_project_capability("automation.manage"))],
    auto: Annotated[AutomationService, Depends(get_automation_service)],
) -> ScheduledTaskView:
    """
    Create a recurring cron automation schedule; requires ``automation.manage``.

    :param project_id: project UUID.
    :param body: schedule configuration.
    :param principal: authenticated caller.
    :param auto: automation service.
    """
    return await auto.create_schedule(project_id, body, actor=principal.actor)


@automation_router.post("/projects/{project_id}/schedules/{schedule_id}/run", dependencies=[Depends(require_csrf)])
async def run_scheduled_task_now(
    project_id: UUID,
    schedule_id: UUID,
    principal: Annotated[Principal, Depends(require_project_capability("automation.manage"))],
    auto: Annotated[AutomationService, Depends(get_automation_service)],
) -> ScheduledTaskRunResult:
    """
    Execute a scheduled automation task immediately and compute its next run; requires ``automation.manage``.

    :param project_id: project UUID.
    :param schedule_id: schedule UUID.
    :param principal: authenticated caller.
    :param auto: automation service.
    """
    return await auto.run_schedule_now(project_id, schedule_id, actor=principal.actor)


@automation_router.delete(
    "/projects/{project_id}/schedules/{schedule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(require_project_capability("automation.manage"))],
)
async def delete_scheduled_task(
    project_id: UUID,
    schedule_id: UUID,
    auto: Annotated[AutomationService, Depends(get_automation_service)],
) -> None:
    """
    Delete a scheduled automation task; requires ``automation.manage``.

    :param project_id: project UUID.
    :param schedule_id: schedule UUID.
    :param auto: automation service.
    """
    await auto.delete_schedule(project_id, schedule_id)


@automation_router.get("/profiles", dependencies=[Depends(current_principal)])
async def list_resource_profiles(
    auto: Annotated[AutomationService, Depends(get_automation_service)],
    kind: str | None = None,
) -> list[ResourceProfileView]:
    """
    List reusable VM and host baseline profiles.

    :param auto: automation service.
    :param kind: optional ``vm`` or ``host`` filter.
    :return: The list of reusable VM and host baseline profiles.
    """
    return await auto.list_profiles(kind=kind)


@automation_router.post("/profiles", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)])
async def create_resource_profile(
    body: ResourceProfileCreate,
    principal: Annotated[Principal, Depends(platform_admin)],
    auto: Annotated[AutomationService, Depends(get_automation_service)],
) -> ResourceProfileView:
    """
    Create a reusable VM or host configuration profile; platform admins only.

    :param body: profile definition.
    :param principal: acting platform admin.
    :param auto: automation service.
    """
    return await auto.create_profile(body, actor=principal.actor)


@automation_router.delete(
    "/profiles/{profile_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def delete_resource_profile(
    profile_id: UUID,
    auto: Annotated[AutomationService, Depends(get_automation_service)],
) -> None:
    """
    Delete a reusable profile; platform admins only.

    :param profile_id: profile UUID.
    :param auto: automation service.
    """
    await auto.delete_profile(profile_id)


@automation_router.get("/tokens", dependencies=[Depends(platform_admin)])
async def list_api_tokens(
    auto: Annotated[AutomationService, Depends(get_automation_service)],
) -> list[ApiTokenView]:
    """
    List API tokens issued for CLI/Terraform automation; platform admins only.

    :param auto: automation service.
    :return: The list of aPI tokens issued for CLI/Terraform automation; platform admins only.
    """
    return await auto.list_tokens()


@automation_router.post("/tokens", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)])
async def create_api_token(
    body: ApiTokenCreate,
    principal: Annotated[Principal, Depends(platform_admin)],
    auto: Annotated[AutomationService, Depends(get_automation_service)],
) -> ApiTokenCreatedView:
    """
    Mint a scoped Bearer API token and return its plaintext secret once; platform admins only.

    :param body: token configuration.
    :param principal: acting platform admin.
    :param auto: automation service.
    """
    return await auto.create_token(body, principal=principal)


@automation_router.delete(
    "/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)]
)
async def revoke_api_token(
    token_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    auto: Annotated[AutomationService, Depends(get_automation_service)],
) -> None:
    """
    Revoke a Bearer API token; platform admins only.

    :param token_id: token UUID.
    :param principal: acting platform admin.
    :param auto: automation service.
    """
    await auto.revoke_token(token_id, actor=principal.actor)


@ha_router.get("", dependencies=[Depends(platform_admin)])
async def get_ha_status(
    ha: Annotated[ClusterHaService, Depends(get_ha_service)],
) -> HaClusterStatusView:
    """
    Inspect multi-replica backend HA leases, active leaders and replica heartbeats; platform admins only.

    :param ha: control-plane HA service.
    """
    return await ha.status(register_self=True)


@ha_router.post("/acquire/{role}", dependencies=[Depends(require_csrf), Depends(platform_admin)])
async def acquire_ha_role(
    role: str,
    ha: Annotated[ClusterHaService, Depends(get_ha_service)],
) -> HaClusterStatusView:
    """
    Acquire or renew leader lease for ``role`` on this backend replica; platform admins only.

    :param role: leader role (``collector`` or ``task_engine``).
    :param ha: control-plane HA service.
    """
    await ha.try_acquire_leader(role)
    return await ha.status(register_self=False)


@ha_router.post("/step-down/{role}", dependencies=[Depends(require_csrf), Depends(platform_admin)])
async def step_down_ha_role(
    role: str,
    ha: Annotated[ClusterHaService, Depends(get_ha_service)],
) -> HaClusterStatusView:
    """
    Step down leadership of ``role`` from this replica; platform admins only.

    :param role: leader role name.
    :param ha: control-plane HA service.
    """
    return await ha.step_down(role)
