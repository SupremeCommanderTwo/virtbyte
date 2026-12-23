"""
HTTP routes for VM live migration and Fault Tolerance pairing.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, status

from virtbyte_backend.dependencies import (
    current_principal,
    get_engine_wake,
    get_request_id,
    get_resilience_service,
    platform_admin,
    require_csrf,
)
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.resilience import (
    FaultToleranceEnableRequest,
    FaultToleranceFailoverRequest,
    FaultTolerancePairView,
    LiveMigrateRequest,
    MigrationOperationView,
)
from virtbyte_backend.services.resilience import ResilienceService

__all__ = ["vm_resilience_router"]

vm_resilience_router = APIRouter(prefix="/api/v1/projects/{project_id}/vms/{vm_id}", tags=["resilience"])

type IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@vm_resilience_router.post("/migrate/live", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def start_live_migration(
    project_id: UUID,
    vm_id: UUID,
    body: LiveMigrateRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> MigrationOperationView:
    """
    Live-migrate a running VM onto another healthy cluster host; platform admins only.

    :param project_id: owning project UUID.
    :param vm_id: managed VM UUID.
    :param body: migration target and tuning options.
    :param principal: acting platform admin.
    :param svc: resilience service.
    :param request_id: correlation request ID.
    :param key: HTTP ``Idempotency-Key``.
    :param wake: wakes task engine after commit.
    """
    op = await svc.start_live_migration(
        project_id, vm_id, body, context=OperationContext(principal.actor, request_id, key)
    )
    if op.task_id is not None:
        wake(
            TaskAccepted(
                task_id=op.task_id,
                vm_id=vm_id,
                task_url=f"/api/v1/projects/{project_id}/tasks/{op.task_id}",
                replayed=False,
            )
        )

    return op


@vm_resilience_router.get("/migrations", dependencies=[Depends(current_principal)])
async def list_vm_migrations(
    project_id: UUID,
    vm_id: UUID,
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
) -> list[MigrationOperationView]:
    """
    List migration history for one managed VM.

    :param project_id: owning project UUID.
    :param vm_id: managed VM UUID.
    :param svc: resilience service.
    :return: The list of migration history for one managed VM.
    """
    return await svc.list_migrations(project_id, vm_id)


@vm_resilience_router.get("/fault-tolerance", dependencies=[Depends(current_principal)])
async def get_fault_tolerance(
    project_id: UUID,
    vm_id: UUID,
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
) -> FaultTolerancePairView | None:
    """
    Inspect Fault Tolerance lockstep pairing for a VM.

    :param project_id: owning project UUID.
    :param vm_id: VM UUID.
    :param svc: resilience service.
    """
    return await svc.get_fault_tolerance(project_id, vm_id)


@vm_resilience_router.post(
    "/fault-tolerance", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)]
)
async def enable_fault_tolerance(
    project_id: UUID,
    vm_id: UUID,
    body: FaultToleranceEnableRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Enable experimental QEMU COLO lockstep secondary pairing on a VM; platform admins only.

    :param project_id: owning project UUID.
    :param vm_id: VM UUID.
    :param body: secondary host and replication settings.
    :param principal: acting platform admin.
    :param svc: resilience service.
    :param request_id: request correlation ID.
    :param key: HTTP ``Idempotency-Key``.
    :param wake: wakes task engine after commit.
    :return: The accepted task, including its replay status.
    """
    accepted = await svc.enable_fault_tolerance(
        project_id, vm_id, body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted


@vm_resilience_router.post(
    "/fault-tolerance/failover", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)]
)
async def failover_fault_tolerance(
    project_id: UUID,
    vm_id: UUID,
    body: FaultToleranceFailoverRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Promote a Fault Tolerance secondary host to active primary.

    :param project_id: owning project UUID.
    :param vm_id: VM UUID.
    :param body: generation guard.
    :param principal: acting platform admin.
    :param svc: resilience service.
    :param request_id: request correlation ID.
    :param key: HTTP ``Idempotency-Key``.
    :param wake: wakes task engine after commit.
    :return: The accepted task, including its replay status.
    """
    accepted = await svc.failover_fault_tolerance(
        project_id, vm_id, body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted


@vm_resilience_router.delete(
    "/fault-tolerance", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)]
)
async def disable_fault_tolerance(
    project_id: UUID,
    vm_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    svc: Annotated[ResilienceService, Depends(get_resilience_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Disable Fault Tolerance protection on a VM.

    :param project_id: owning project UUID.
    :param vm_id: VM UUID.
    :param principal: acting platform admin.
    :param svc: resilience service.
    :param request_id: request correlation ID.
    :param key: HTTP ``Idempotency-Key``.
    :param wake: wakes task engine after commit.
    :return: The accepted task, including its replay status.
    """
    accepted = await svc.disable_fault_tolerance(
        project_id, vm_id, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted
