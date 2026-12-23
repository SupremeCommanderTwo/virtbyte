"""
HTTP API for project ISO library, disk moves, and OVA import/export.
"""

import asyncio
from collections.abc import Callable
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request, status

from virtbyte_backend.dependencies import (
    get_engine_wake,
    get_image_worker,
    get_request_id,
    get_storage_ops_service,
    get_upload_slots,
    platform_admin,
    require_csrf,
    require_project_permission,
)
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.domain.storage_transfer import PoolDestination, UploadStream
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.routes.storage.ova_exports import ova_exports_router
from virtbyte_backend.routes.uploads import declared_upload_length, require_octet_stream, stream_upload_body
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.storage_ops import (
    DiskMoveRequest,
    IsoAttachRequest,
    IsoImageView,
    IsoReserveRequest,
    IsoUrlPullRequest,
    OvaImportView,
)
from virtbyte_backend.services.storage_ops import StorageOpsService
from virtbyte_backend.services.storage_ops.disk_move import DiskMoveInput
from virtbyte_backend.workers.images import ImageWorker

__all__ = ["project_storage_router"]

MAX_ISO_UPLOAD_BYTES: Final[int] = 4 * (1 << 30)
MAX_OVA_UPLOAD_BYTES: Final[int] = 2 * (1 << 30)

project_storage_router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["storage"])

type IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@project_storage_router.get(
    "/storage/isos",
    response_model=list[IsoImageView],
    dependencies=[Depends(require_project_permission(Permission.VIEW))],
)
async def list_project_isos(
    project_id: UUID,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> list[IsoImageView]:
    """
    List ISO library entries belonging to ``project_id``.

    :param project_id: project UUID.
    :param storage: storage operations service.
    :return: The list of iSO library entries belonging to ``project_id``.
    """
    return await storage.list_isos(project_id)


@project_storage_router.post(
    "/storage/isos",
    response_model=IsoImageView,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def reserve_iso(
    project_id: UUID,
    body: IsoReserveRequest,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> IsoImageView:
    """
    Reserve an ISO library entry before uploading content; platform admins only.

    :param project_id: project UUID.
    :param body: ISO name, SHA-256 and size.
    :param storage: storage operations service.
    """
    return await storage.reserve_iso(project_id, body)


@project_storage_router.put(
    "/storage/isos/{iso_id}/content",
    response_model=IsoImageView,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def upload_iso(
    project_id: UUID,
    iso_id: UUID,
    request: Request,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
    upload_slots: Annotated[asyncio.Semaphore, Depends(get_upload_slots)],
) -> IsoImageView:
    """
    Upload the bytes of a reserved ISO library entry.

    :param project_id: project UUID.
    :param iso_id: reserved ISO UUID.
    :param request: streaming octet-stream request.
    :param storage: storage operations service.
    :param upload_slots: upload concurrency guard.
    """
    require_octet_stream(request, upload_slots)
    length = declared_upload_length(request, max_bytes=MAX_ISO_UPLOAD_BYTES)

    async with upload_slots:
        return await storage.upload_iso(project_id, iso_id, stream_upload_body(request), length)


@project_storage_router.post(
    "/storage/isos/pull-url",
    response_model=IsoImageView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def pull_iso_from_url(
    project_id: UUID,
    body: IsoUrlPullRequest,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> IsoImageView:
    """
    Download an ISO image directly onto a host agent's libvirt pool without backend staging.

    :param project_id: project UUID.
    :param body: ISO name, source URL, target node/pool, and optional digest/byte bounds.
    :param storage: storage operations service.
    """
    return await storage.isos.pull_iso_from_url(project_id, body)


@project_storage_router.delete(
    "/storage/isos/{iso_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def delete_iso(
    project_id: UUID,
    iso_id: UUID,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> None:
    """
    Delete an ISO library entry; platform admins only.

    :param project_id: project UUID.
    :param iso_id: ISO image UUID.
    :param storage: storage operations service.
    """
    await storage.delete_iso(project_id, iso_id)


@project_storage_router.post(
    "/storage/ova/import",
    response_model=OvaImportView,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def import_ova(
    project_id: UUID,
    request: Request,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
    image_worker: Annotated[ImageWorker | None, Depends(get_image_worker)],
    upload_slots: Annotated[asyncio.Semaphore, Depends(get_upload_slots)],
    background_tasks: BackgroundTasks,
    node_id: UUID | None = None,
    pool_uuid: UUID | None = None,
    volume_name: str | None = None,
) -> OvaImportView:
    """
    Import an uploaded ``.ova`` archive directly onto a host agent libvirt pool or legacy backend store.

    :param project_id: target project UUID.
    :param request: streaming octet-stream request carrying the ``.ova`` tar archive.
    :param storage: storage operations service.
    :param image_worker: background image normalizer, if configured.
    :param upload_slots: upload concurrency guard.
    :param background_tasks: background worker wake hook.
    :param node_id: optional host node UUID for stateless agent pool import.
    :param pool_uuid: optional target libvirt pool UUID on ``node_id``.
    :param volume_name: optional target qcow2 volume filename inside ``pool_uuid``.
    """
    require_octet_stream(request, upload_slots)
    length = declared_upload_length(request, max_bytes=MAX_OVA_UPLOAD_BYTES)

    destination = (
        PoolDestination(node_id, pool_uuid, volume_name) if node_id is not None and pool_uuid is not None else None
    )
    async with upload_slots:
        result = await storage.ova.import_ova(
            project_id, UploadStream(stream_upload_body(request), length), destination=destination
        )

    if result.image_state == "PENDING" and image_worker is not None:
        background_tasks.add_task(image_worker.wake)

    return result


@project_storage_router.post(
    "/vms/{vm_id}/iso/attach",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_csrf)],
)
async def attach_vm_iso(
    project_id: UUID,
    vm_id: UUID,
    body: IsoAttachRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Attach or eject a project ISO image, including while a VM is running; platform admins only.

    :param project_id: project UUID.
    :param vm_id: managed VM UUID.
    :param body: ISO UUID or ``null`` to detach, plus expected VM generation.
    :param principal: platform admin caller.
    :param storage: storage operations service.
    :param request_id: correlation id.
    :param key: ``Idempotency-Key``.
    :param wake: wakes task engine.
    :return: The accepted task, including its replay status.
    """
    accepted = await storage.attach_iso(
        project_id, vm_id, body=body, context=OperationContext(principal.actor, request_id, key)
    )
    wake(accepted)
    return accepted


@project_storage_router.post(
    "/vms/{vm_id}/disks/{disk_id}/move",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_csrf)],
)
async def move_vm_disk(
    project_id: UUID,
    vm_id: UUID,
    disk_id: UUID,
    body: DiskMoveRequest,
    principal: Annotated[Principal, Depends(platform_admin)],
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
    request_id: Annotated[str, Depends(get_request_id)],
    key: IdempotencyKey,
    wake: Annotated[Callable[[TaskAccepted], None], Depends(get_engine_wake)],
) -> TaskAccepted:
    """
    Move an owned disk of a stopped VM between same-node storage pools; platform admins only.

    :param project_id: project UUID.
    :param vm_id: managed VM UUID.
    :param disk_id: virtual disk UUID.
    :param body: destination pool ID and expected VM generation.
    :param principal: platform admin caller.
    :param storage: storage operations service.
    :param request_id: correlation id.
    :param key: ``Idempotency-Key``.
    :param wake: wakes task engine.
    :return: The accepted task, including its replay status.
    """
    accepted = await storage.move_disk(
        VmRef(project_id, vm_id),
        disk_id,
        body=DiskMoveInput(body.target_pool_id, body.expected_generation),
        context=OperationContext(principal.actor, request_id, key),
    )
    wake(accepted)
    return accepted


project_storage_router.include_router(ova_exports_router)
