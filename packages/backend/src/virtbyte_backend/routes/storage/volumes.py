"""
HTTP API for host libvirt storage pool volume upload, download, clone, resize, and deletion.
"""

import asyncio
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import StreamingResponse

from virtbyte_backend.dependencies import get_storage_ops_service, get_upload_slots, platform_admin, require_csrf
from virtbyte_backend.routes.uploads import declared_upload_length, require_octet_stream, stream_upload_body
from virtbyte_backend.schemas.storage_ops import (
    CloneVolumeRequest,
    CreateVolumeRequest,
    PullPoolVolumeRequest,
    ResizeVolumeRequest,
)
from virtbyte_backend.services.storage_ops import StorageOpsService
from virtbyte_contracts.storage import (
    DEFAULT_VOLUME_FORMAT,
    VolumeEntry,
    VolumeFormatKind,
    VolumeUploadResult,
    VolumeUploadSpec,
)

__all__ = ["MAX_POOL_VOLUME_UPLOAD_BYTES", "volumes_router"]

MAX_POOL_VOLUME_UPLOAD_BYTES: Final[int] = 4 * (1 << 30)

volumes_router = APIRouter()


@volumes_router.get(
    "/pools/{node_id}/{pool_uuid}/volumes",
    response_model=list[VolumeEntry],
    dependencies=[Depends(platform_admin)],
)
async def list_pool_volumes(
    node_id: UUID,
    pool_uuid: UUID,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> list[VolumeEntry]:
    """
    List volumes inside a host storage pool for the datastore browser.

    :param node_id: host node UUID.
    :param pool_uuid: libvirt pool UUID.
    :param storage: storage operations service.
    :return: The list of volumes inside a host storage pool for the datastore browser.
    """
    return await storage.list_volumes(node_id, pool_uuid)


@volumes_router.post(
    "/pools/{node_id}/{pool_uuid}/volumes",
    response_model=VolumeEntry,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def create_pool_volume(
    node_id: UUID,
    pool_uuid: UUID,
    body: CreateVolumeRequest,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> VolumeEntry:
    """
    Create a blank volume inside a host storage pool.

    :param node_id: host node UUID.
    :param pool_uuid: libvirt pool UUID.
    :param body: volume parameters.
    :param storage: storage operations service.
    """
    return await storage.create_volume(node_id, pool_uuid, body)


@volumes_router.delete(
    "/pools/{node_id}/{pool_uuid}/volumes/{volume_name}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def delete_pool_volume(
    node_id: UUID,
    pool_uuid: UUID,
    volume_name: str,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
    wipe: bool = False,
) -> None:
    """
    Delete a volume inside a host storage pool.

    :param node_id: host node UUID.
    :param pool_uuid: libvirt pool UUID.
    :param volume_name: safe volume filename.
    :param storage: storage operations service.
    :param wipe: wipe volume contents before deleting.
    """
    await storage.delete_volume(node_id, pool_uuid, volume_name, wipe=wipe)


@volumes_router.put(
    "/pools/{node_id}/{pool_uuid}/volumes/{volume_name}/content",
    response_model=VolumeUploadResult,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def upload_pool_volume(
    node_id: UUID,
    pool_uuid: UUID,
    volume_name: str,
    request: Request,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
    upload_slots: Annotated[asyncio.Semaphore, Depends(get_upload_slots)],
    fmt: VolumeFormatKind = DEFAULT_VOLUME_FORMAT,
    sha256: Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")] = None,
    validate_image: bool = False,
) -> VolumeUploadResult:
    """
    Stream an uploaded file directly into a libvirt storage pool volume on ``node_id``.

    :param node_id: host node UUID.
    :param pool_uuid: target libvirt pool UUID.
    :param volume_name: safe target volume filename.
    :param request: streaming octet-stream request.
    :param storage: storage operations service.
    :param upload_slots: upload concurrency guard.
    :param fmt: target volume format (``raw`` or ``qcow2``).
    :param sha256: optional expected source SHA-256 digest.
    :param validate_image: run ``qemu-img`` safety validation on the agent host.
    """
    require_octet_stream(request, upload_slots)
    length = declared_upload_length(request, max_bytes=MAX_POOL_VOLUME_UPLOAD_BYTES)

    async with upload_slots:
        return await storage.pools.upload_volume(
            node_id,
            VolumeUploadSpec(
                pool_uuid, volume_name, length, fmt=fmt, expected_sha256=sha256, validate_image=validate_image
            ),
            stream_upload_body(request),
        )


@volumes_router.get(
    "/pools/{node_id}/{pool_uuid}/volumes/{volume_name}/content",
    dependencies=[Depends(platform_admin)],
)
async def download_pool_volume(
    node_id: UUID,
    pool_uuid: UUID,
    volume_name: str,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> StreamingResponse:
    """
    Stream a libvirt pool volume's bytes directly from the host agent.

    :param node_id: host node UUID.
    :param pool_uuid: libvirt pool UUID.
    :param volume_name: safe volume filename.
    :param storage: storage operations service.
    """
    chunks = await storage.pools.download_volume(node_id, pool_uuid, volume_name)
    headers = {"Content-Disposition": f'attachment; filename="{volume_name}"'}
    return StreamingResponse(chunks, media_type="application/octet-stream", headers=headers)


@volumes_router.post(
    "/pools/{node_id}/{pool_uuid}/volumes/pull",
    response_model=VolumeUploadResult,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def pull_pool_volume_from_url(
    node_id: UUID,
    pool_uuid: UUID,
    body: PullPoolVolumeRequest,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> VolumeUploadResult:
    """
    Instruct ``node_id``'s agent to download an HTTP(S) image or ISO directly into ``pool_uuid``.

    :param node_id: host node UUID.
    :param pool_uuid: target libvirt pool UUID.
    :param body: source URL, target filename, media kind and optional digest/byte bounds.
    :param storage: storage operations service.
    """
    return await storage.pools.pull_volume_from_url(node_id, pool_uuid, body)


@volumes_router.post(
    "/pools/{node_id}/{pool_uuid}/volumes/clone",
    response_model=VolumeEntry,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def clone_pool_volume(
    node_id: UUID,
    pool_uuid: UUID,
    body: CloneVolumeRequest,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> VolumeEntry:
    """
    Clone an existing libvirt pool volume inside ``pool_uuid`` or from another pool on ``node_id``.

    :param node_id: host node UUID.
    :param pool_uuid: destination libvirt pool UUID.
    :param body: source pool/volume and target volume name.
    :param storage: storage operations service.
    """
    return await storage.pools.clone_volume(node_id, pool_uuid, body)


@volumes_router.patch(
    "/pools/{node_id}/{pool_uuid}/volumes/{volume_name}",
    response_model=VolumeEntry,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def resize_pool_volume(
    node_id: UUID,
    pool_uuid: UUID,
    volume_name: str,
    body: ResizeVolumeRequest,
    storage: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
) -> VolumeEntry:
    """
    Resize an existing libvirt pool volume on ``node_id``.

    :param node_id: host node UUID.
    :param pool_uuid: libvirt pool UUID.
    :param volume_name: safe volume filename.
    :param body: target capacity in GiB.
    :param storage: storage operations service.
    """
    return await storage.pools.resize_volume(node_id, pool_uuid, volume_name, body)
