"""
HTTP API for asynchronous VM OVA archive exports, streaming downloads, and cleanup.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, status
from fastapi.responses import StreamingResponse

from virtbyte_backend.dependencies import (
    get_engine_wake,
    get_request_id,
    get_storage_ops_service,
    platform_admin,
    require_csrf,
    require_project_permission,
)
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.schemas.storage_ops import OvaAccepted, OvaExportRequest, OvaExportView
from virtbyte_backend.services.storage_ops import StorageOpsService

__all__ = ["ova_exports_router"]

ova_exports_router = APIRouter()

type IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@ova_exports_router.get(
    "/vms/{vm_id}/ova-exports",
    response_model=list[OvaExportView],
    dependencies=[Depends(require_project_permission(Permission.VIEW))],
)
async def list_ova_exports(
    project_id: UUID,
    vm_id: UUID,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> list[OvaExportView]:
    """
    List OVA exports belonging to a project VM.

    :param project_id: project UUID.
    :param vm_id: managed VM UUID.
    :param storage: storage operations service.
    :return: The list of oVA exports belonging to a project VM.
    """
    return await storage.ova.list_ova_exports(project_id, vm_id)


@ova_exports_router.post(
    "/vms/{vm_id}/ova-exports",
    response_model=OvaAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_csrf)],
)
async def create_ova_export(
    project_id: UUID,
    vm_id: UUID,
    body: OvaExportRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[OvaAccepted], None], Depends(get_engine_wake)],
) -> OvaAccepted:
    """
    Queue an asynchronous OVA archive export for a stopped VM; platform admins only.

    :param project_id: project UUID.
    :param vm_id: managed VM UUID.
    :param body: archive name and expected VM generation.
    :param principal: platform admin caller.
    :param storage: storage operations service.
    :param request_id: correlation id.
    :param key: ``Idempotency-Key``.
    :param wake: wakes task engine.
    """
    accepted = await storage.ova.start_ova_export(
        project_id, vm_id, body=body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted


@ova_exports_router.get("/vms/{vm_id}/ova-exports/{export_id}/download", dependencies=[Depends(platform_admin)])
async def download_ova_export(
    project_id: UUID,
    vm_id: UUID,
    export_id: UUID,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> StreamingResponse:
    """
    Stream a completed OVA archive from the host agent over mTLS; platform admins only.

    :param project_id: project UUID.
    :param vm_id: managed VM UUID.
    :param export_id: OVA export UUID.
    :param storage: storage operations service.
    """
    filename, chunks = await storage.ova.stream_ova_export(project_id, vm_id, export_id)
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    return StreamingResponse(chunks, media_type="application/ovf", headers=headers)


@ova_exports_router.delete(
    "/vms/{vm_id}/ova-exports/{export_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def delete_ova_export(
    project_id: UUID,
    vm_id: UUID,
    export_id: UUID,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> None:
    """
    Delete an OVA export record and remove its archive from the agent; platform admins only.

    :param project_id: project UUID.
    :param vm_id: managed VM UUID.
    :param export_id: OVA export UUID.
    :param storage: storage operations service.
    """
    await storage.ova.delete_ova_export(project_id, vm_id, export_id)
