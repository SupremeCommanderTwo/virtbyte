"""
Host storage pool lifecycle, datastore volume browser and OVA export endpoints.
"""

import asyncio
from pathlib import Path
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, StreamingResponse
from libvirtpy.client import AsyncLibvirtClient

from virtbyte_agent.dependencies import get_libvirt, require_ova_store, require_storage_admin
from virtbyte_agent.integrations.ova_store import OvaStore
from virtbyte_agent.services.kms import HostSecretService
from virtbyte_agent.services.storage import HostStorageService
from virtbyte_contracts.agent import (
    DISK_IO_TUNE_PATH,
    DISK_RECLAIM_PATH,
    HOST_SECRETS_PATH,
    OVA_PATH,
    STORAGE_POOLS_PATH,
    STORAGE_SOURCES_PATH,
)
from virtbyte_contracts.kms import LibvirtSecretResult, LibvirtSecretSyncSpec
from virtbyte_contracts.ova import MAX_OVA_BYTES
from virtbyte_contracts.storage import (
    DEFAULT_VOLUME_FORMAT,
    AgentOvaImportResult,
    DiskIoTuneResult,
    DiskIoTuneSpec,
    DiskReclaimResult,
    DiskReclaimSpec,
    HostPoolResult,
    PoolUrlPullSpec,
    StoragePoolCreateSpec,
    StorageSourceDiscoverSpec,
    StorageSourceEntry,
    VolumeCloneSpec,
    VolumeCreateSpec,
    VolumeEntry,
    VolumeFormatKind,
    VolumeResizeSpec,
    VolumeUploadResult,
    VolumeUploadSpec,
)

__all__ = ["MAX_POOL_UPLOAD_BYTES", "router"]

MAX_POOL_UPLOAD_BYTES: Final[int] = 4 * (1 << 30)

router = APIRouter()


@router.post(STORAGE_POOLS_PATH, response_model=HostPoolResult)
async def define_storage_pool(
    spec: StoragePoolCreateSpec,
    storage: Annotated[HostStorageService, Depends(require_storage_admin)],
) -> HostPoolResult:
    """
    Define, start and refresh a libvirt storage pool on this host.

    :param spec: typed pool definition.
    :param storage: host storage manager.
    """
    return await storage.apply_pool(spec)


@router.post(f"{STORAGE_POOLS_PATH}/{{pool_uuid}}/refresh", response_model=HostPoolResult)
async def refresh_storage_pool(
    pool_uuid: UUID,
    storage: Annotated[HostStorageService, Depends(require_storage_admin)],
) -> HostPoolResult:
    """
    Refresh a host storage pool's capacity and volume listing.

    :param pool_uuid: libvirt pool UUID.
    :param storage: host storage manager.
    """
    return await storage.refresh_pool(pool_uuid)


@router.delete(f"{STORAGE_POOLS_PATH}/{{pool_uuid}}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_storage_pool(
    pool_uuid: UUID,
    storage: Annotated[HostStorageService, Depends(require_storage_admin)],
) -> None:
    """
    Stop and undefine a libvirt storage pool on this host.

    :param pool_uuid: libvirt pool UUID.
    :param storage: host storage manager.
    """
    await storage.remove_pool(pool_uuid)


@router.get(f"{STORAGE_POOLS_PATH}/{{pool_uuid}}/volumes", response_model=list[VolumeEntry])
async def list_pool_volumes(
    pool_uuid: UUID,
    storage: Annotated[HostStorageService, Depends(require_storage_admin)],
) -> list[VolumeEntry]:
    """
    Browse volumes inside a libvirt storage pool.

    :param pool_uuid: libvirt pool UUID.
    :param storage: host storage manager.
    """
    return await storage.list_volumes(pool_uuid)


@router.post(f"{STORAGE_POOLS_PATH}/{{pool_uuid}}/volumes", response_model=VolumeEntry)
async def create_pool_volume(
    pool_uuid: UUID,
    spec: VolumeCreateSpec,
    storage: Annotated[HostStorageService, Depends(require_storage_admin)],
) -> VolumeEntry:
    """
    Create a blank volume inside a host storage pool.

    :param pool_uuid: libvirt pool UUID.
    :param spec: typed volume specification.
    :param storage: host storage manager.
    """
    return await storage.create_volume(pool_uuid, spec)


@router.delete(f"{STORAGE_POOLS_PATH}/{{pool_uuid}}/volumes/{{volume_name}}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_pool_volume(
    pool_uuid: UUID,
    volume_name: str,
    storage: Annotated[HostStorageService, Depends(require_storage_admin)],
    wipe: bool = False,
) -> None:
    """
    Delete a volume inside a host storage pool.

    :param pool_uuid: libvirt pool UUID.
    :param volume_name: safe volume filename.
    :param storage: host storage manager.
    :param wipe: wipe volume contents before deleting.
    """
    if "/" in volume_name or "\\" in volume_name or ".." in volume_name:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid volume name")
    await storage.delete_volume(pool_uuid, volume_name, wipe=wipe)


@router.put(
    f"{STORAGE_POOLS_PATH}/{{pool_uuid}}/volumes/{{volume_name}}/content",
    response_model=VolumeUploadResult,
)
async def upload_pool_volume(
    pool_uuid: UUID,
    volume_name: str,
    request: Request,
    storage: Annotated[HostStorageService, Depends(require_storage_admin)],
    fmt: VolumeFormatKind = DEFAULT_VOLUME_FORMAT,
    sha256: Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")] = None,
    validate_image: bool = False,
) -> VolumeUploadResult:
    """
    Stream uploaded bytes (and optional qcow2/raw validation) directly into a libvirt pool volume.

    :param pool_uuid: target libvirt pool UUID.
    :param volume_name: safe volume filename.
    :param request: HTTP octet-stream upload carrying ``Content-Length``.
    :param storage: host storage manager.
    :param fmt: target volume format when ``validate_image`` is ``False``.
    :param sha256: optional declared lowercase hex SHA-256 of the source upload.
    :param validate_image: validate and normalize uploaded boot disk image via ``qemu-img``.
    """
    declared = request.headers.get("content-length", "")
    if not declared.isdigit() or not 0 < int(declared) <= MAX_POOL_UPLOAD_BYTES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "missing or out-of-range Content-Length")

    return await storage.upload_volume_content(
        VolumeUploadSpec(
            pool_uuid, volume_name, int(declared), fmt=fmt, expected_sha256=sha256, validate_image=validate_image
        ),
        request.stream(),
    )


@router.get(f"{STORAGE_POOLS_PATH}/{{pool_uuid}}/volumes/{{volume_name}}/content")
async def download_pool_volume(
    pool_uuid: UUID,
    volume_name: str,
    storage: Annotated[HostStorageService, Depends(require_storage_admin)],
) -> StreamingResponse:
    """
    Stream a libvirt pool volume's bytes over mTLS.

    :param pool_uuid: libvirt pool UUID.
    :param volume_name: safe volume filename.
    :param storage: host storage manager.
    """
    chunks, entry = await storage.open_volume_download(pool_uuid, volume_name)
    headers = {"Content-Disposition": f'attachment; filename="{entry.name}"'}
    return StreamingResponse(chunks, media_type="application/octet-stream", headers=headers)


@router.post(f"{STORAGE_POOLS_PATH}/{{pool_uuid}}/volumes/pull", response_model=VolumeUploadResult)
async def pull_pool_volume_from_url(
    pool_uuid: UUID,
    spec: PoolUrlPullSpec,
    storage: Annotated[HostStorageService, Depends(require_storage_admin)],
) -> VolumeUploadResult:
    """
    Download a remote HTTP(S) image or ISO straight into ``pool_uuid`` on this host.

    :param pool_uuid: target libvirt pool UUID.
    :param spec: source URL, target volume name, media kind and optional checksum/byte count.
    :param storage: host storage manager.
    """
    return await storage.pull_volume_from_url(pool_uuid, spec)


@router.post(f"{STORAGE_POOLS_PATH}/{{pool_uuid}}/ova/import", response_model=AgentOvaImportResult)
async def import_ova_to_pool(
    pool_uuid: UUID,
    request: Request,
    storage: Annotated[HostStorageService, Depends(require_storage_admin)],
    volume_name: Annotated[str | None, Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")] = None,
) -> AgentOvaImportResult:
    """
    Stream an ``.ova`` archive directly to the host, extract/validate its disk, and store as qcow2 in ``pool_uuid``.

    :param pool_uuid: target libvirt pool UUID.
    :param request: HTTP octet-stream upload carrying ``Content-Length``.
    :param storage: host storage manager.
    :param volume_name: optional target volume filename inside the pool.
    """
    declared = request.headers.get("content-length", "")
    if not declared.isdigit() or not 0 < int(declared) <= MAX_OVA_BYTES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "missing or out-of-range Content-Length")

    return await storage.import_ova_to_pool(
        pool_uuid,
        request.stream(),
        int(declared),
        volume_name=volume_name,
    )


@router.post(f"{STORAGE_POOLS_PATH}/{{pool_uuid}}/volumes/clone", response_model=VolumeEntry)
async def clone_pool_volume(
    pool_uuid: UUID,
    spec: VolumeCloneSpec,
    storage: Annotated[HostStorageService, Depends(require_storage_admin)],
) -> VolumeEntry:
    """
    Clone an existing libvirt storage volume into ``pool_uuid``.

    :param pool_uuid: target libvirt pool UUID.
    :param spec: source pool/volume and new target name.
    :param storage: host storage manager.
    """
    return await storage.clone_volume(pool_uuid, spec)


@router.patch(f"{STORAGE_POOLS_PATH}/{{pool_uuid}}/volumes/{{volume_name}}", response_model=VolumeEntry)
async def resize_pool_volume(
    pool_uuid: UUID,
    volume_name: str,
    spec: VolumeResizeSpec,
    storage: Annotated[HostStorageService, Depends(require_storage_admin)],
) -> VolumeEntry:
    """
    Resize an existing libvirt storage pool volume.

    :param pool_uuid: libvirt pool UUID.
    :param volume_name: safe volume filename.
    :param spec: target volume capacity in bytes.
    :param storage: host storage manager.
    """
    return await storage.resize_volume(pool_uuid, volume_name, spec)


@router.post(f"{STORAGE_SOURCES_PATH}/discover", response_model=list[StorageSourceEntry])
async def discover_storage_sources(
    spec: StorageSourceDiscoverSpec,
    storage: Annotated[HostStorageService, Depends(require_storage_admin)],
) -> list[StorageSourceEntry]:
    """
    Discover NFS exports, iSCSI IQNs, or LVM volume groups on this host.

    :param spec: pool backend filter and optional host target.
    :param storage: host storage manager.
    """
    return await storage.discover_sources(spec)


@router.put(DISK_IO_TUNE_PATH, response_model=DiskIoTuneResult)
async def apply_disk_io_tune(
    spec: DiskIoTuneSpec,
    storage: Annotated[HostStorageService, Depends(require_storage_admin)],
) -> DiskIoTuneResult:
    """
    Set per-disk IOPS/bytes QoS throttles on a VM domain.

    :param spec: domain UUID, disk target, and QoS caps.
    :param storage: host storage manager.
    """
    return await storage.apply_disk_io_tune(spec)


@router.post(DISK_RECLAIM_PATH, response_model=DiskReclaimResult)
async def reclaim_disk_filesystems(
    spec: DiskReclaimSpec,
    storage: Annotated[HostStorageService, Depends(require_storage_admin)],
) -> DiskReclaimResult:
    """
    Trigger TRIM/UNMAP filesystem space reclamation on a running domain.

    :param spec: domain UUID and optional mount point filter.
    :param storage: host storage manager.
    """
    return await storage.reclaim_domain_filesystems(spec)


@router.get(f"{OVA_PATH}/{{export_id}}")
async def download_ova_export(
    export_id: UUID,
    ova: Annotated[OvaStore, Depends(require_ova_store)],
) -> FileResponse:
    """
    Download a completed OVA archive over mTLS.

    :param export_id: OVA export UUID.
    :param ova: agent OVA archive store.
    """
    path: Path = ova.archive_path(export_id)
    if not await asyncio.to_thread(path.is_file):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "OVA export not found")
    return FileResponse(path, media_type="application/ovf", filename=f"{export_id}.ova")


@router.delete(f"{OVA_PATH}/{{export_id}}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_ova_export(
    export_id: UUID,
    ova: Annotated[OvaStore, Depends(require_ova_store)],
) -> None:
    """
    Delete a completed OVA archive from the agent store.

    :param export_id: OVA export UUID.
    :param ova: agent OVA archive store.
    """
    ova.delete_export(export_id)


@router.post(HOST_SECRETS_PATH, response_model=LibvirtSecretResult)
async def apply_libvirt_secret(
    spec: LibvirtSecretSyncSpec,
    _storage: Annotated[HostStorageService, Depends(require_storage_admin)],
    client: Annotated[AsyncLibvirtClient, Depends(get_libvirt)],
) -> LibvirtSecretResult:
    """
    Define or update a libvirt volume encryption secret on this host.

    :param spec: secret UUID, volume usage target, and base64 key material.
    :param _storage: verifies storage-admin capability is enabled.
    :param client: writable libvirt connection.
    """
    return await HostSecretService(client).apply_secret(spec)


@router.delete(f"{HOST_SECRETS_PATH}/{{secret_uuid}}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_libvirt_secret(
    secret_uuid: UUID,
    _storage: Annotated[HostStorageService, Depends(require_storage_admin)],
    client: Annotated[AsyncLibvirtClient, Depends(get_libvirt)],
) -> None:
    """
    Undefine a libvirt volume encryption secret idempotently.

    :param secret_uuid: libvirt secret UUID.
    :param _storage: verifies storage-admin capability is enabled.
    :param client: writable libvirt connection.
    """
    await HostSecretService(client).remove_secret(secret_uuid)
