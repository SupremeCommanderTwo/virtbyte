"""
HTTP API routes for vSphere-style multi-tier vApp lifecycle and boot/shutdown orchestration.
"""

from collections.abc import Callable
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, status

from virtbyte_backend.dependencies import (
    get_engine_wake,
    get_request_id,
    get_vapp_service,
    require_csrf,
    require_project_permission,
)
from virtbyte_backend.dependencies.services.bulk_vm import get_bulk_executor
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.domain.vapps import VappDirection
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.vsphere import (
    VappActionRequest,
    VappCreate,
    VappExecutionResult,
    VappPlanStepView,
    VappUpdate,
    VappView,
)
from virtbyte_backend.services.vapps import VappService
from virtbyte_backend.services.vm_dispatch import BulkVmExecutor, BulkVmTarget

__all__ = ["router"]

DEFAULT_PREVIEW_VAPP_PLAN_DIRECTION: Final = "start"

router = APIRouter(prefix="/api/v1/projects/{project_id}/vapps", tags=["vapps"])

type IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@router.get("", response_model=list[VappView], dependencies=[Depends(require_project_permission(Permission.VIEW))])
async def list_vapps(
    project_id: UUID,
    vapps: Annotated[VappService, Depends(get_vapp_service)],
) -> list[VappView]:
    """
    List all multi-tier vApps in ``project_id``.

    :param project_id: project UUID.
    :param vapps: vApp service.
    :return: All multi-tier vApps in ``project_id``.
    """
    return await vapps.list_vapps(project_id)


@router.post("", response_model=VappView, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)])
async def create_vapp(
    project_id: UUID,
    body: VappCreate,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    vapps: Annotated[VappService, Depends(get_vapp_service)],
) -> VappView:
    """
    Create a vApp defining ordered VM boot tiers and transition delays.

    :param project_id: project UUID.
    :param body: vApp payload.
    :param principal: authenticated caller holding ``vm.operate``.
    :param vapps: vApp service.
    """
    return await vapps.create_vapp(project_id, body, owner_user_id=principal.user_id, actor=principal.actor)


@router.get(
    "/{vapp_id}",
    response_model=VappView,
    dependencies=[Depends(require_project_permission(Permission.VIEW))],
)
async def get_vapp(
    project_id: UUID,
    vapp_id: UUID,
    vapps: Annotated[VappService, Depends(get_vapp_service)],
) -> VappView:
    """
    Return one vApp and its ordered member VMs.

    :param project_id: project UUID.
    :param vapp_id: vApp UUID.
    :param vapps: vApp service.
    :return: One vApp and its ordered member VMs.
    """
    return await vapps.get_vapp(project_id, vapp_id)


@router.put("/{vapp_id}", response_model=VappView, dependencies=[Depends(require_csrf)])
async def update_vapp(
    project_id: UUID,
    vapp_id: UUID,
    body: VappUpdate,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    vapps: Annotated[VappService, Depends(get_vapp_service)],
) -> VappView:
    """
    Update a vApp's metadata or replace its tier ordering.

    :param project_id: project UUID.
    :param vapp_id: vApp UUID.
    :param body: updated metadata and/or member list.
    :param principal: authenticated caller.
    :param vapps: vApp service.
    """
    return await vapps.update_vapp(project_id, vapp_id, body, actor=principal.actor)


@router.delete("/{vapp_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf)])
async def delete_vapp(
    project_id: UUID,
    vapp_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    vapps: Annotated[VappService, Depends(get_vapp_service)],
) -> None:
    """
    Delete a vApp definition without deleting its VMs.

    :param project_id: project UUID.
    :param vapp_id: vApp UUID.
    :param principal: authenticated caller.
    :param vapps: vApp service.
    """
    await vapps.delete_vapp(project_id, vapp_id, actor=principal.actor)


@router.get(
    "/{vapp_id}/plan",
    response_model=list[VappPlanStepView],
    dependencies=[Depends(require_project_permission(Permission.VIEW))],
)
async def preview_vapp_plan(
    project_id: UUID,
    vapp_id: UUID,
    vapps: Annotated[VappService, Depends(get_vapp_service)],
    direction: Annotated[VappDirection, Query()] = DEFAULT_PREVIEW_VAPP_PLAN_DIRECTION,
) -> list[VappPlanStepView]:
    """
    Preview the ordered startup, reverse shutdown, or snapshot schedule for ``vapp_id``.

    :param project_id: project UUID.
    :param vapp_id: vApp UUID.
    :param vapps: vApp service.
    :param direction: orchestration direction.
    """
    return await vapps.preview_plan(project_id, vapp_id, direction=direction)


@router.post("/{vapp_id}/start", response_model=VappExecutionResult, dependencies=[Depends(require_csrf)])
async def start_vapp(
    project_id: UUID,
    vapp_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    vapps: Annotated[VappService, Depends(get_vapp_service)],
    executor: Annotated[BulkVmExecutor, Depends(get_bulk_executor)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
    body: VappActionRequest | None = None,
) -> VappExecutionResult:
    """
    Queue ordered tier startup tasks across a vApp respecting configured boot delays.

    :param project_id: project UUID.
    :param vapp_id: vApp UUID.
    :param principal: authenticated caller.
    :param vapps: vApp service.
    :param executor: bulk VM admission.
    :param request_id: HTTP correlation ID.
    :param key: ``Idempotency-Key`` prefix.
    :param wake: wakes the task engine for every queued task.
    :param body: optional override options.
    """
    result, accepted_tasks = await vapps.execute_action(
        BulkVmTarget(project_id, vapp_id, principal, OperationContext(principal.actor, request_id, key)),
        direction="start",
        body=body or VappActionRequest(),
        executor=executor,
    )
    for accepted in accepted_tasks:
        wake(accepted)

    return result


@router.post("/{vapp_id}/stop", response_model=VappExecutionResult, dependencies=[Depends(require_csrf)])
async def stop_vapp(
    project_id: UUID,
    vapp_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    vapps: Annotated[VappService, Depends(get_vapp_service)],
    executor: Annotated[BulkVmExecutor, Depends(get_bulk_executor)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
    body: VappActionRequest | None = None,
) -> VappExecutionResult:
    """
    Queue reverse-tier shutdown or poweroff tasks across a vApp.

    :param project_id: project UUID.
    :param vapp_id: vApp UUID.
    :param principal: authenticated caller.
    :param vapps: vApp service.
    :param executor: bulk VM admission.
    :param request_id: HTTP correlation ID.
    :param key: ``Idempotency-Key`` prefix.
    :param wake: wakes the task engine for every queued task.
    :param body: optional override options.
    """
    result, accepted_tasks = await vapps.execute_action(
        BulkVmTarget(project_id, vapp_id, principal, OperationContext(principal.actor, request_id, key)),
        direction="stop",
        body=body or VappActionRequest(),
        executor=executor,
    )
    for accepted in accepted_tasks:
        wake(accepted)

    return result


@router.post("/{vapp_id}/snapshot", response_model=VappExecutionResult, dependencies=[Depends(require_csrf)])
async def snapshot_vapp(
    project_id: UUID,
    vapp_id: UUID,
    principal: Annotated[Principal, Depends(require_project_permission(Permission.OPERATE))],
    vapps: Annotated[VappService, Depends(get_vapp_service)],
    executor: Annotated[BulkVmExecutor, Depends(get_bulk_executor)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
    body: VappActionRequest | None = None,
) -> VappExecutionResult:
    """
    Queue coordinated snapshot creation tasks across every member VM in a vApp.

    :param project_id: project UUID.
    :param vapp_id: vApp UUID.
    :param principal: authenticated caller.
    :param vapps: vApp service.
    :param executor: bulk VM admission.
    :param request_id: HTTP correlation ID.
    :param key: ``Idempotency-Key`` prefix.
    :param wake: wakes the task engine for every queued task.
    :param body: optional snapshot prefix override.
    """
    result, accepted_tasks = await vapps.execute_action(
        BulkVmTarget(project_id, vapp_id, principal, OperationContext(principal.actor, request_id, key)),
        direction="snapshot",
        body=body or VappActionRequest(),
        executor=executor,
    )
    for accepted in accepted_tasks:
        wake(accepted)

    return result
