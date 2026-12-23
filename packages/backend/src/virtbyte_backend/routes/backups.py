"""
The backups HTTP API: list, export, restore, delete backups and manage schedules.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, status

from virtbyte_backend.dependencies import (
    get_backup_service,
    get_engine_wake,
    get_request_id,
    require_csrf,
    require_vm_permission,
)
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.schemas.backups import (
    BackupAccepted,
    BackupCreate,
    BackupDelete,
    BackupRestore,
    BackupScheduleCreate,
    BackupScheduleView,
    BackupView,
)
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.services.backups import BackupService

__all__ = ["router"]

router = APIRouter(prefix="/api/v1/projects/{project_id}/vms/{vm_id}", tags=["backups"])

type IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@router.get("/backups", dependencies=[Depends(require_vm_permission("vm.view"))])
async def list_backups(
    project_id: UUID,
    vm_id: UUID,
    backups: Annotated[BackupService, Depends(get_backup_service)],
) -> list[BackupView]:
    """
    List backups of one VM, newest first.

    :param project_id: project UUID.
    :param vm_id: VM UUID.
    :param backups: backup service.
    :return: The list of backups of one VM, newest first.
    """
    return await backups.list_backups(project_id, vm_id)


@router.post("/backups", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_csrf)])
async def create_backup(
    project_id: UUID,
    vm_id: UUID,
    body: BackupCreate,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.backup", missing_as_forbidden=True))],
    backups: Annotated[BackupService, Depends(get_backup_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> BackupAccepted:
    """
    Queue an exported checksummed backup for a VM; allowed for admins, VM owners, or ``vm.backup`` holders.

    :param project_id: project UUID.
    :param vm_id: VM UUID.
    :param body: backup label and generation.
    :param principal: authenticated caller authorized for VM backups.
    :param backups: backup service.
    :param request_id: request correlation id.
    :param key: ``Idempotency-Key``.
    :param wake: wakes task engine.
    """
    accepted = await backups.create(
        VmRef(project_id, vm_id),
        body=body,
        context=OperationContext(principal.actor, request_id, key),
        owner_user_id=principal.user_id,
    )
    wake(accepted)
    return accepted


@router.post(
    "/backups/{backup_id}/restore",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_csrf)],
)
async def restore_backup(
    project_id: UUID,
    vm_id: UUID,
    backup_id: UUID,
    body: BackupRestore,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.backup", missing_as_forbidden=True))],
    backups: Annotated[BackupService, Depends(get_backup_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> BackupAccepted:
    """
    Queue a checksum-verified disk restore from ``backup_id``; allowed for admins, VM owners, or ``vm.backup`` holders.

    :param project_id: project UUID.
    :param vm_id: VM UUID.
    :param backup_id: backup UUID.
    :param body: confirmation name and expected generation.
    :param principal: authenticated caller authorized for VM backups.
    :param backups: backup service.
    :param request_id: correlation id.
    :param key: ``Idempotency-Key``.
    :param wake: wakes task engine.
    """
    accepted = await backups.restore(
        VmRef(project_id, vm_id), backup_id, body=body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted


@router.post(
    "/backups/{backup_id}/delete",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_csrf)],
)
async def delete_backup(
    project_id: UUID,
    vm_id: UUID,
    backup_id: UUID,
    body: BackupDelete,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.backup", missing_as_forbidden=True))],
    backups: Annotated[BackupService, Depends(get_backup_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> BackupAccepted:
    """
    Queue deletion of a backup archive on its host; allowed for admins, VM owners, or ``vm.backup`` holders.

    :param project_id: project UUID.
    :param vm_id: VM UUID.
    :param backup_id: backup UUID.
    :param body: expected VM generation.
    :param principal: authenticated caller authorized for VM backups.
    :param backups: backup service.
    :param request_id: correlation id.
    :param key: ``Idempotency-Key``.
    :param wake: wakes task engine.
    """
    accepted = await backups.delete(
        VmRef(project_id, vm_id),
        backup_id,
        expected_generation=body.expected_generation,
        context=OperationContext(principal.actor, request_id, key),
    )
    wake(accepted)
    return accepted


@router.get("/backup-schedules", dependencies=[Depends(require_vm_permission("vm.view"))])
async def list_backup_schedules(
    project_id: UUID,
    vm_id: UUID,
    backups: Annotated[BackupService, Depends(get_backup_service)],
) -> list[BackupScheduleView]:
    """
    List recurring backup schedules attached to ``vm_id``.

    :param project_id: project UUID.
    :param vm_id: VM UUID.
    :param backups: backup service.
    :return: The list of recurring backup schedules attached to ``vm_id``.
    """
    return await backups.list_schedules(project_id, vm_id)


@router.post(
    "/backup-schedules",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
)
async def create_backup_schedule(
    project_id: UUID,
    vm_id: UUID,
    body: BackupScheduleCreate,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.backup", missing_as_forbidden=True))],
    backups: Annotated[BackupService, Depends(get_backup_service)],
) -> BackupScheduleView:
    """
    Create a recurring backup schedule for ``vm_id``; allowed for admins, VM owners, or ``vm.backup`` holders.

    :param project_id: project UUID.
    :param vm_id: VM UUID.
    :param body: cron schedule and retention count.
    :param principal: authenticated caller authorized for VM backups.
    :param backups: backup service.
    """
    return await backups.create_schedule(project_id, vm_id, body=body, owner_user_id=principal.user_id)


@router.delete(
    "/backup-schedules/{schedule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(require_vm_permission("vm.backup", missing_as_forbidden=True))],
)
async def delete_backup_schedule(
    project_id: UUID,
    vm_id: UUID,
    schedule_id: UUID,
    backups: Annotated[BackupService, Depends(get_backup_service)],
) -> None:
    """
    Delete one backup schedule of ``vm_id``; allowed for admins, VM owners, or ``vm.backup`` holders.

    :param project_id: project UUID.
    :param vm_id: VM UUID.
    :param schedule_id: schedule UUID.
    :param backups: backup service.
    """
    await backups.delete_schedule(project_id, vm_id, schedule_id)
