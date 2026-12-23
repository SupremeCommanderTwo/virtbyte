"""
The snapshots HTTP API: list, take, revert to and delete snapshots.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, status

from virtbyte_backend.dependencies import (
    get_engine_wake,
    get_request_id,
    get_snapshot_service,
    require_csrf,
    require_vm_permission,
)
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.snapshots import (
    SnapshotAccepted,
    SnapshotCreate,
    SnapshotDelete,
    SnapshotDeleteAllResult,
    SnapshotRevert,
    SnapshotView,
)
from virtbyte_backend.services.snapshots import SnapshotService

__all__ = ["router"]


router = APIRouter(prefix="/api/v1/projects/{project_id}/vms/{vm_id}/snapshots", tags=["snapshots"])

type IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@router.get("", dependencies=[Depends(require_vm_permission("vm.view"))])
async def list_snapshots(
    project_id: UUID,
    vm_id: UUID,
    snapshots: Annotated[SnapshotService, Depends(get_snapshot_service)],
) -> list[SnapshotView]:
    """
    List a VM's snapshots, oldest first.

    :param project_id: the project.
    :param vm_id: the VM.
    :param snapshots: the snapshot service.
    :return: A VM's snapshots, oldest first.
    """
    return await snapshots.list_snapshots(project_id, vm_id)


@router.post("", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def create_snapshot(
    project_id: UUID,
    vm_id: UUID,
    body: SnapshotCreate,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.snapshot", missing_as_forbidden=True))],
    snapshots: Annotated[SnapshotService, Depends(get_snapshot_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> SnapshotAccepted:
    """
    Queue a snapshot of a VM; allowed for admins, VM owners, or ``vm.snapshot`` holders.

    :param project_id: the project.
    :param vm_id: the VM.
    :param body: the name and the generation the caller saw.
    :param principal: authenticated caller authorized for VM snapshots.
    :param snapshots: the snapshot service.
    :param request_id: correlates the audit event with this request.
    :param key: the ``Idempotency-Key``.
    :param wake: wakes the task engine after the response.
    :return: The accepted snapshot operation and corresponding task.
    """
    accepted = await snapshots.create(
        project_id, vm_id, body=body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted


@router.post("/delete-all", response_model=SnapshotDeleteAllResult, dependencies=[Depends(require_csrf)])
async def delete_all_snapshots(
    project_id: UUID,
    vm_id: UUID,
    body: SnapshotDelete,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.snapshot", missing_as_forbidden=True))],
    snapshots: Annotated[SnapshotService, Depends(get_snapshot_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> SnapshotDeleteAllResult:
    """
    Purge failed snapshots and queue deletion of the next leaf snapshot in tree order.

    :param project_id: project UUID.
    :param vm_id: VM UUID.
    :param body: generation check payload.
    :param principal: authenticated caller authorized for VM snapshots.
    :param snapshots: snapshot service.
    :param request_id: HTTP request correlation ID.
    :param key: ``Idempotency-Key``.
    :param wake: wakes task engine if a delete task was queued.
    """
    result = await snapshots.delete_all(
        project_id,
        vm_id,
        expected_generation=body.expected_generation,
        context=OperationContext(principal.actor, request_id, key),
    )
    if result.queued is not None:
        wake(result.queued)

    return result


@router.post("/{snapshot_id}/revert", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def revert_snapshot(
    project_id: UUID,
    vm_id: UUID,
    snapshot_id: UUID,
    body: SnapshotRevert,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.snapshot", missing_as_forbidden=True))],
    snapshots: Annotated[SnapshotService, Depends(get_snapshot_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> SnapshotAccepted:
    """
    Queue a return to a snapshot; allowed for admins, VM owners, or ``vm.snapshot`` holders.

    :param project_id: the project.
    :param vm_id: the VM.
    :param snapshot_id: the snapshot.
    :param body: the typed name and the generation the caller saw.
    :param principal: authenticated caller authorized for VM snapshots.
    :param snapshots: the snapshot service.
    :param request_id: correlates the audit event with this request.
    :param key: the ``Idempotency-Key``.
    :param wake: wakes the task engine after the response.
    :return: The accepted snapshot operation and corresponding task.
    """
    accepted = await snapshots.revert(
        VmRef(project_id, vm_id), snapshot_id, body=body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted


@router.post("/{snapshot_id}/delete", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def delete_snapshot(
    project_id: UUID,
    vm_id: UUID,
    snapshot_id: UUID,
    body: SnapshotDelete,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.snapshot", missing_as_forbidden=True))],
    snapshots: Annotated[SnapshotService, Depends(get_snapshot_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> SnapshotAccepted:
    """
    Queue deletion of a snapshot; allowed for admins, VM owners, or ``vm.snapshot`` holders.

    :param project_id: the project.
    :param vm_id: the VM.
    :param snapshot_id: the snapshot.
    :param body: the generation the caller saw.
    :param principal: authenticated caller authorized for VM snapshots.
    :param snapshots: the snapshot service.
    :param request_id: correlates the audit event with this request.
    :param key: the ``Idempotency-Key``.
    :param wake: wakes the task engine after the response.
    :return: The accepted snapshot operation and corresponding task.
    """
    accepted = await snapshots.delete(
        VmRef(project_id, vm_id),
        snapshot_id,
        expected_generation=body.expected_generation,
        context=OperationContext(principal.actor, request_id, key),
    )
    wake(accepted)
    return accepted
