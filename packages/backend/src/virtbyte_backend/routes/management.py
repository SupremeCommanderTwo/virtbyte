"""
The management HTTP API: rename, force-stop, configure, delete, clean up.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, status

from virtbyte_backend.dependencies import (
    get_engine_wake,
    get_management_service,
    get_request_id,
    require_csrf,
    require_vm_permission,
)
from virtbyte_backend.domain.operation_context import AuditContext, OperationContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.schemas.compute import ManagedVmView, TaskAccepted
from virtbyte_backend.schemas.management import (
    CleanupRequest,
    ConfigureRequest,
    DeleteRequest,
    ForceStopRequest,
    RenameRequest,
)
from virtbyte_backend.services.management import ManagementService

__all__ = ["router"]


router = APIRouter(prefix="/api/v1/projects/{project_id}/vms/{vm_id}", tags=["management"])

type IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@router.post("/rename", dependencies=[Depends(require_csrf)])
async def rename(
    project_id: UUID,
    vm_id: UUID,
    body: RenameRequest,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.configure", missing_as_forbidden=True))],
    management: Annotated[ManagementService, Depends(get_management_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> ManagedVmView:
    """
    Change the label the platform shows for a VM; allowed for admins, VM owners, or ``vm.configure`` holders.

    :param project_id: the project.
    :param vm_id: the VM.
    :param body: the new label and the generation the caller saw.
    :param principal: authenticated caller authorized to configure the VM.
    :param management: the management service.
    :param request_id: correlates the audit event with this request.
    """
    return await management.rename(project_id, vm_id, audit=AuditContext(principal.actor, request_id), body=body)


@router.post("/force-stop", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def force_stop(
    project_id: UUID,
    vm_id: UUID,
    body: ForceStopRequest,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.force_stop", missing_as_forbidden=True))],
    management: Annotated[ManagementService, Depends(get_management_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Cut a VM's power after a graceful shutdown failed; allowed for admins, owners, or ``vm.operate`` holders.

    This can corrupt guest data. It replaces a waiting graceful shutdown.

    :param project_id: the project.
    :param vm_id: the VM.
    :param body: the generation the caller saw and why.
    :param principal: authenticated caller authorized to force-stop the VM.
    :param management: the management service.
    :param request_id: correlates the audit event with this request.
    :param key: the ``Idempotency-Key``.
    :param wake: wakes the task engine after the response.
    :return: The accepted task, including its replay status.
    """
    accepted = await management.force_stop(
        VmRef(project_id, vm_id), body=body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted


@router.post("/force-reboot", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def force_reboot(
    project_id: UUID,
    vm_id: UUID,
    body: ForceStopRequest,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.force_stop", missing_as_forbidden=True))],
    management: Annotated[ManagementService, Depends(get_management_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Force a VM power cycle with an audited operator reason.

    :param project_id: the project.
    :param vm_id: the VM.
    :param body: the generation the caller saw and why.
    :param principal: authenticated caller authorized to force-stop the VM.
    :param management: the management service.
    :param request_id: correlates the audit event with this request.
    :param key: the ``Idempotency-Key``.
    :param wake: wakes the task engine after the response.
    :return: The accepted task, including its replay status.
    """
    accepted = await management.force_reboot(
        VmRef(project_id, vm_id), body=body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted


@router.post("/configure", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def configure(
    project_id: UUID,
    vm_id: UUID,
    body: ConfigureRequest,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.configure", missing_as_forbidden=True))],
    management: Annotated[ManagementService, Depends(get_management_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Redefine a stopped, platform-created VM; allowed for admins, VM owners, or ``vm.configure`` holders.

    :param project_id: the project.
    :param vm_id: the VM.
    :param body: the target configuration.
    :param principal: authenticated caller authorized to configure the VM.
    :param management: the management service.
    :param request_id: correlates the audit event with this request.
    :param key: the ``Idempotency-Key``.
    :param wake: wakes the task engine after the response.
    :return: The accepted task, including its replay status.
    """
    accepted = await management.configure(
        VmRef(project_id, vm_id),
        body,
        expected_generation=body.expected_generation,
        context=OperationContext(principal.actor, request_id, key),
    )
    wake(accepted)
    return accepted


@router.post("/delete", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def delete(
    project_id: UUID,
    vm_id: UUID,
    body: DeleteRequest,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.delete", missing_as_forbidden=True))],
    management: Annotated[ManagementService, Depends(get_management_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Delete a stopped, platform-created VM; allowed for admins, VM owners, or ``vm.delete`` holders.

    Acceptance is not removal: follow the task.

    :param project_id: the project.
    :param vm_id: the VM.
    :param body: the generation, the typed name and what to do with the disks.
    :param principal: authenticated caller authorized to delete the VM.
    :param management: the management service.
    :param request_id: correlates the audit event with this request.
    :param key: the ``Idempotency-Key``.
    :param wake: wakes the task engine after the response.
    :return: The accepted task, including its replay status.
    """
    accepted = await management.delete(
        project_id, vm_id, body=body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted


@router.post("/retained-disks/cleanup", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def cleanup(
    project_id: UUID,
    vm_id: UUID,
    body: CleanupRequest,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.delete", missing_as_forbidden=True))],
    management: Annotated[ManagementService, Depends(get_management_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Permanently remove a deleted VM's retained disks; allowed for admins, VM owners, or ``vm.delete`` holders.

    :param project_id: the project.
    :param vm_id: the deleted VM.
    :param body: the tombstone's generation and the typed name.
    :param principal: authenticated caller authorized to delete the VM.
    :param management: the management service.
    :param request_id: correlates the audit event with this request.
    :param key: the ``Idempotency-Key``.
    :param wake: wakes the task engine after the response.
    :return: The accepted task, including its replay status.
    """
    accepted = await management.cleanup(
        project_id, vm_id, body=body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted
