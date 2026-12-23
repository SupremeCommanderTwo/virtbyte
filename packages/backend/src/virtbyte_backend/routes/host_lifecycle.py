"""
Host lifecycle HTTP routes: maintenance drain/evacuate and patch inspection/application.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from virtbyte_backend.dependencies import (
    get_engine_wake,
    get_host_lifecycle_service,
    get_request_id,
    platform_admin,
    require_csrf,
)
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.host_lifecycle import (
    HostEvacuateBody,
    HostEvacuateView,
    HostPatchApplyBody,
    HostPatchCheckView,
    HostPatchRunView,
)
from virtbyte_backend.services.host_lifecycle import HostLifecycleService

__all__ = ["router"]

router = APIRouter(prefix="/api/v1/nodes/{node_id}", tags=["host-lifecycle"])


@router.post("/evacuate", dependencies=[Depends(require_csrf)])
async def evacuate_node(
    node_id: UUID,
    body: HostEvacuateBody,
    principal: Annotated[Principal, Depends(platform_admin)],
    lifecycle: Annotated[HostLifecycleService, Depends(get_host_lifecycle_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> HostEvacuateView:
    """
    Put a host into maintenance mode, live-migrate eligible guests, and drain remaining guests; platform admins only.

    :param node_id: node to evacuate.
    :param body: maintenance reason, version, strategy and evacuation options.
    :param principal: acting platform admin.
    :param lifecycle: host lifecycle service.
    :param request_id: request correlation id.
    :param wake: wakes the durable task engine when live migrations are queued.
    """
    view = await lifecycle.evacuate(node_id, audit=AuditContext(principal.actor, request_id), body=body)
    if view.migration_task_ids:
        wake(
            TaskAccepted(
                task_id=view.migration_task_ids[0],
                vm_id=view.migrated_vms[0] if view.migrated_vms else node_id,
                task_url=f"/api/v1/nodes/{node_id}/evacuate",
                replayed=False,
            )
        )

    return view


@router.get("/patches", dependencies=[Depends(platform_admin)])
async def list_host_patch_runs(
    node_id: UUID,
    lifecycle: Annotated[HostLifecycleService, Depends(get_host_lifecycle_service)],
) -> list[HostPatchRunView]:
    """
    List recorded host patch checks and runs for a node; platform admins only.

    :param node_id: node id.
    :param lifecycle: host lifecycle service.
    :return: The list of recorded host patch checks and runs for a node; platform admins only.
    """
    return await lifecycle.list_patch_runs(node_id)


@router.post("/patches/check", dependencies=[Depends(require_csrf)])
async def check_host_patches(
    node_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    lifecycle: Annotated[HostLifecycleService, Depends(get_host_lifecycle_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> HostPatchCheckView:
    """
    Ask a node agent for pending OS and hypervisor patches; platform admins only.

    :param node_id: node id.
    :param principal: acting platform admin.
    :param lifecycle: host lifecycle service.
    :param request_id: request correlation id.
    """
    return await lifecycle.check_patches(node_id, audit=AuditContext(principal.actor, request_id))


@router.post("/patches/apply", dependencies=[Depends(require_csrf)])
async def apply_host_patches(
    node_id: UUID,
    body: HostPatchApplyBody,
    principal: Annotated[Principal, Depends(platform_admin)],
    lifecycle: Annotated[HostLifecycleService, Depends(get_host_lifecycle_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> HostPatchRunView:
    """
    Apply patches on a node currently in maintenance mode; platform admins only.

    :param node_id: node id.
    :param body: stage, notes and reboot policy.
    :param principal: acting platform admin.
    :param lifecycle: host lifecycle service.
    :param request_id: request correlation id.
    """
    return await lifecycle.apply_patches(node_id, audit=AuditContext(principal.actor, request_id), body=body)
