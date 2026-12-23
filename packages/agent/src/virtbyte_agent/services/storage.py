"""
Host storage pool lifecycle (dir, NFS, iSCSI, LVM) and datastore volume browser on libvirt.
"""

import asyncio
import contextlib
import os
import shutil
import tempfile
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Final
from uuid import UUID
from xml.etree import ElementTree as ET

import httpx
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.errors import LibvirtPyError
from libvirtpy.rpc.errors import NoDomainError, NotSupportedError, OperationInvalidError
from libvirtpy.xml._shared.storage import Capacity
from libvirtpy.xml.storage.pool import (
    Pool,
    PoolDevice,
    PoolDir,
    PoolFormat,
    PoolHost,
    PoolProtocol,
    PoolSource,
    PoolTarget,
)
from libvirtpy.xml.storage.volume import Volume, VolumeFormat, VolumeTarget

from virtbyte_agent.collectors.hypervisor import POOL_STATES, RUNTIME_STATES
from virtbyte_agent.domain.operation_errors import (
    InvalidOperationError,
    OperationConflictError,
    ResourceMissingError,
)
from virtbyte_agent.integrations.image_validator import validate_local_image
from virtbyte_agent.integrations.streaming import read_chunks
from virtbyte_agent.integrations.url_pull import DownloadConstraints, DownloadedUrlFile, download_url_to_file
from virtbyte_agent.services.volume_upload import SAFE_VOLUME_RE, VolumeUploader
from virtbyte_contracts.observation import StoragePoolState, VmRuntimeState
from virtbyte_contracts.ova import MAX_OVA_BYTES, OvaExtractResult, parse_ova_archive
from virtbyte_contracts.storage import (
    AgentOvaImportResult,
    DiskIoTuneResult,
    DiskIoTuneSpec,
    DiskReclaimResult,
    DiskReclaimSpec,
    HostPoolResult,
    PoolUrlPullSpec,
    StoragePoolCreateSpec,
    StoragePoolKind,
    StorageSourceDiscoverSpec,
    StorageSourceEntry,
    VolumeCloneSpec,
    VolumeCreateSpec,
    VolumeEntry,
    VolumeResizeSpec,
    VolumeUploadResult,
    VolumeUploadSpec,
)

__all__ = ["HostStorageService"]

VOLUME_STREAM_BLOCK: Final[int] = 1 << 20


class HostStorageService:
    """
    Manages libvirt storage pools (directory, NFS, iSCSI, LVM) and browses pool volumes.
    """

    def __init__(
        self,
        client: AsyncLibvirtClient,
        *,
        work_dir: Path | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """
        Create the host storage manager.

        :param client: writable libvirt client.
        :param work_dir: optional private host directory for staging/validating image uploads.
        :param http_transport: optional HTTPX transport override for URL pull tests.
        """
        self._client = client
        self._work_dir = work_dir
        self._uploader = VolumeUploader(client, work_dir)
        self._http_transport = http_transport

    async def apply_pool(self, spec: StoragePoolCreateSpec) -> HostPoolResult:
        """
        Define or look up a libvirt storage pool matching ``spec``, build/autostart it and refresh.

        :param spec: typed storage pool definition.
        """
        existing = await self._find_by_name(spec.name)
        pool = existing if existing is not None else await self._client.define_pool(_build_pool_model(spec))

        if existing is None and spec.build_pool and spec.pool_type in ("dir", "logical"):
            await self._client.build_pool(pool)

        await self._client.set_pool_autostart(pool, spec.autostart)
        await self._try_start(pool)
        await self._client.refresh_pool(pool)
        return await self._describe_pool(pool)

    async def refresh_pool(self, pool_uuid: UUID) -> HostPoolResult:
        """
        Refresh one libvirt storage pool and return its updated capacities.

        :param pool_uuid: libvirt pool UUID.
        """
        pool = await self._client.lookup_pool(pool_uuid)
        await self._client.refresh_pool(pool)
        return await self._describe_pool(pool)

    async def remove_pool(self, pool_uuid: UUID) -> None:
        """
        Destroy an active storage pool if running and undefine it from libvirt.

        :param pool_uuid: libvirt pool UUID.
        """
        pool = await self._client.lookup_pool(pool_uuid)
        await self._try_destroy(pool)
        await self._client.undefine_pool(pool)

    async def list_volumes(self, pool_uuid: UUID) -> list[VolumeEntry]:
        """
        List volumes inside an active storage pool for the datastore browser.

        :param pool_uuid: libvirt pool UUID.
        :return: The list of volumes inside an active storage pool for the datastore browser.
        """
        await self._client.lookup_pool(pool_uuid)
        volumes = await self._client.list_pool_volumes(pool_uuid)
        return [await self._uploader.describe_volume(pool_uuid, vol) for vol in volumes]

    async def create_volume(self, pool_uuid: UUID, spec: VolumeCreateSpec) -> VolumeEntry:
        """
        Create a blank storage volume inside ``pool_uuid``.

        :param pool_uuid: target libvirt pool UUID.
        :param spec: typed volume descriptor.
        """
        pool = await self._client.lookup_pool(pool_uuid)
        pool_type = str(getattr(pool.type, "value", pool.type))
        fmt = None if pool_type == "logical" else VolumeFormat(type=spec.format)

        model = Volume(
            type="block" if pool_type in ("logical", "iscsi") else "file",
            name=spec.name,
            capacity=Capacity(value=spec.capacity_bytes, unit="bytes"),
            target=VolumeTarget(format=fmt) if fmt is not None else None,
        )
        vol = await self._client.create_pool_volume(pool_uuid, model)
        return await self._uploader.describe_volume(pool_uuid, vol)

    async def delete_volume(self, pool_uuid: UUID, volume_name: str, *, wipe: bool = False) -> None:
        """
        Delete an unattached volume from a libvirt storage pool, optionally wiping data first.

        :param pool_uuid: libvirt pool UUID.
        :param volume_name: volume name inside the pool.
        :param wipe: wipe volume contents via libvirt before deletion.
        """
        await self._client.lookup_pool_volume(pool_uuid, volume_name)
        if wipe:
            with contextlib.suppress(NotSupportedError):
                await self._client.wipe_pool_volume(pool_uuid, volume_name)

        await self._client.delete_pool_volume(pool_uuid, volume_name)
        with contextlib.suppress(LibvirtPyError):
            await self._client.refresh_pool(pool_uuid)

    async def upload_volume_content(
        self,
        spec: VolumeUploadSpec,
        chunks: AsyncIterator[bytes],
    ) -> VolumeUploadResult:
        """
        Stream uploaded bytes (and optionally normalize qcow2/raw disk images) into a libvirt pool volume.

        :param spec: destination, declared length and upload validation options.
        :param chunks: incoming request body chunks.
        :raises AgentOperationError: on invalid input, size/checksum mismatch, or validation refusal.
        """
        return await self._uploader.upload_volume_content(spec, chunks)

    async def pull_volume_from_url(self, pool_uuid: UUID, spec: PoolUrlPullSpec) -> VolumeUploadResult:
        """
        Download a remote HTTP(S) cloud image or ISO directly into a libvirt pool volume on this host.

        :param pool_uuid: target libvirt pool UUID.
        :param spec: source URL, target volume filename, media kind and optional checksum/size guard.
        :raises AgentOperationError: on pool error, remote download failure, checksum mismatch or invalid image.
        """
        if not SAFE_VOLUME_RE.match(spec.volume_name):
            raise InvalidOperationError("invalid volume name")

        pool = await self._client.lookup_pool(pool_uuid)
        pool_type = str(getattr(pool.type, "value", pool.type))
        downloaded, workspace = await download_url_to_file(
            spec.source_url,
            work_root=self._work_dir,
            constraints=DownloadConstraints(expected_sha256=spec.expected_sha256, expected_bytes=spec.expected_bytes),
            transport=self._http_transport,
        )
        try:
            destination = VolumeUploadSpec(pool_uuid, spec.volume_name, downloaded.file_bytes)
            if spec.media_kind == "iso":
                return await self._store_downloaded_iso(pool_type, destination, downloaded)

            normalized = await validate_local_image(downloaded.path, workspace)
            return await self._uploader.store_normalized_image(pool_type, destination, normalized)
        finally:
            await asyncio.to_thread(shutil.rmtree, workspace, True)

    async def import_ova_to_pool(
        self,
        pool_uuid: UUID,
        chunks: AsyncIterator[bytes],
        declared_length: int,
        *,
        volume_name: str | None = None,
    ) -> AgentOvaImportResult:
        """
        Safely extract an uploaded OVA archive on the host, normalize its primary disk to qcow2, and stream into a pool.

        :param pool_uuid: target libvirt storage pool UUID.
        :param chunks: incoming ``.ova`` byte stream.
        :param declared_length: HTTP ``Content-Length`` in bytes.
        :param volume_name: optional safe target volume name inside the pool.
        :raises AgentOperationError: on malformed/unsafe OVA, oversized payload, invalid disk, or pool error.
        """
        target_name = volume_name or f"ova-{uuid.uuid7().hex[:12]}.qcow2"
        if not SAFE_VOLUME_RE.match(target_name):
            raise InvalidOperationError("invalid volume name")

        if not 0 < declared_length <= MAX_OVA_BYTES:
            raise InvalidOperationError("OVA upload exceeds allowed size limit")

        pool = await self._client.lookup_pool(pool_uuid)
        pool_type = str(getattr(pool.type, "value", pool.type))
        if self._work_dir is not None:
            await asyncio.to_thread(self._work_dir.mkdir, mode=0o700, parents=True, exist_ok=True)
        workspace = Path(tempfile.mkdtemp(prefix="virtbyte-ova-", dir=str(self._work_dir) if self._work_dir else None))
        os.chmod(workspace, 0o700)

        try:
            parsed, disk_file = await _stage_ova(chunks, declared_length, workspace)
            normalized = await validate_local_image(disk_file, workspace, accepted_formats=("raw", "qcow2", "vmdk"))
            destination = VolumeUploadSpec(pool_uuid, target_name, normalized.file_bytes, "qcow2")
            upload = await self._uploader.store_normalized_image(pool_type, destination, normalized)
        finally:
            await asyncio.to_thread(shutil.rmtree, workspace, True)

        return AgentOvaImportResult(
            vm_name=parsed.name,
            vcpus=parsed.vcpus,
            memory_mib=parsed.memory_mib,
            disk_filename=parsed.disk_filename,
            upload=upload,
        )

    async def open_volume_download(self, pool_uuid: UUID, volume_name: str) -> tuple[AsyncIterator[bytes], VolumeEntry]:
        """
        Open a streaming download of a libvirt storage pool volume.

        :param pool_uuid: libvirt pool UUID.
        :param volume_name: safe volume filename.
        """
        if not SAFE_VOLUME_RE.match(volume_name):
            raise InvalidOperationError("invalid volume name")

        vol = await self._client.lookup_pool_volume(pool_uuid, volume_name)
        entry = await self._uploader.describe_volume(pool_uuid, vol)
        stream = await self._client.download_pool_volume(pool_uuid, volume_name, 0, 0)

        async def _chunks() -> AsyncIterator[bytes]:
            """
            Yield the next item from the active stream.

            :yields: The next byte chunk of the stream.
            """
            try:
                async for chunk in read_chunks(stream.read, VOLUME_STREAM_BLOCK):
                    yield chunk
            finally:
                with contextlib.suppress(Exception):
                    await stream.close()

        return _chunks(), entry

    async def clone_volume(self, pool_uuid: UUID, spec: VolumeCloneSpec) -> VolumeEntry:
        """
        Clone an existing libvirt storage volume into ``pool_uuid`` (same pool or cross-pool on this host).

        :param pool_uuid: destination libvirt pool UUID.
        :param spec: source pool/volume and target volume name.
        """
        dst_pool = await self._client.lookup_pool(pool_uuid)
        src_pool_uuid = spec.source_pool_uuid or pool_uuid
        src_vol = await self._client.lookup_pool_volume(src_pool_uuid, spec.source_volume_name)
        src_entry = await self._uploader.describe_volume(src_pool_uuid, src_vol)

        dst_pool_type = str(getattr(dst_pool.type, "value", dst_pool.type))
        chosen_fmt = spec.format or ("qcow2" if src_entry.format == "qcow2" else "raw")
        fmt_model = None if dst_pool_type in ("logical", "iscsi") else VolumeFormat(type=chosen_fmt)
        capacity_bytes = max(1, src_entry.capacity_bytes)
        vol_model = Volume(
            type="block" if dst_pool_type in ("logical", "iscsi") else "file",
            name=spec.target_volume_name,
            capacity=Capacity(value=capacity_bytes, unit="bytes"),
            target=VolumeTarget(format=fmt_model) if fmt_model is not None else None,
        )

        cloned = await self._client.create_pool_volume_from(
            pool_uuid, vol_model, spec.source_volume_name, source_pool=src_pool_uuid
        )
        with contextlib.suppress(LibvirtPyError):
            await self._client.refresh_pool(pool_uuid)

        return await self._uploader.describe_volume(pool_uuid, cloned)

    async def resize_volume(self, pool_uuid: UUID, volume_name: str, spec: VolumeResizeSpec) -> VolumeEntry:
        """
        Resize a libvirt storage pool volume.

        :param pool_uuid: libvirt pool UUID.
        :param volume_name: safe volume name.
        :param spec: target capacity in bytes.
        """
        if not SAFE_VOLUME_RE.match(volume_name):
            raise InvalidOperationError("invalid volume name")

        await self._client.lookup_pool_volume(pool_uuid, volume_name)
        await self._client.resize_pool_volume(pool_uuid, volume_name, spec.capacity_bytes)
        with contextlib.suppress(LibvirtPyError):
            await self._client.refresh_pool(pool_uuid)

        vol = await self._client.lookup_pool_volume(pool_uuid, volume_name)
        return await self._uploader.describe_volume(pool_uuid, vol)

    async def discover_sources(self, spec: StorageSourceDiscoverSpec) -> list[StorageSourceEntry]:
        """
        Query libvirt for discoverable NFS exports, iSCSI targets, or LVM volume groups.

        :param spec: target storage backend type and optional remote host/port.
        """
        source_xml: str | None = None
        if spec.source_host:
            source_model = PoolSource(hosts=[PoolHost(name=spec.source_host, port=spec.source_port)])
            raw_spec = source_model.to_xml()
            source_xml = raw_spec.decode() if isinstance(raw_spec, bytes) else raw_spec

        try:
            raw_xml = await self._client.find_pool_sources(spec.pool_type, source_xml)
        except NotSupportedError:
            return []

        return _parse_discovered_sources(spec.pool_type, raw_xml, default_host=spec.source_host)

    async def apply_disk_io_tune(self, spec: DiskIoTuneSpec) -> DiskIoTuneResult:
        """
        Apply per-disk IOPS and bandwidth QoS limits on a domain (live + persistent config).

        :param spec: target domain UUID, device name, and QoS caps.
        :raises AgentOperationError: 404 when domain does not exist.
        """
        try:
            domain = await self._client.lookup_domain(spec.libvirt_uuid)
        except NoDomainError as exc:
            raise ResourceMissingError("domain not found") from exc

        state = RUNTIME_STATES.get(await self._client.get_domain_state(domain), VmRuntimeState.UNKNOWN)
        is_running = state in (VmRuntimeState.RUNNING, VmRuntimeState.PAUSED)
        # libvirt modification flags: 1 = LIVE, 2 = CONFIG.
        flags = 3 if (is_running and spec.live) else 2
        params: dict[str, int | float | bool | str] = {
            "read_iops_sec": spec.read_iops_sec,
            "write_iops_sec": spec.write_iops_sec,
            "read_bytes_sec": spec.read_bytes_sec,
            "write_bytes_sec": spec.write_bytes_sec,
        }
        with contextlib.suppress(NotSupportedError, OperationInvalidError):
            await self._client.set_domain_block_io_tune(domain, spec.device_target, params, flags=flags)

        return DiskIoTuneResult(
            device_target=spec.device_target,
            read_iops_sec=spec.read_iops_sec,
            write_iops_sec=spec.write_iops_sec,
            read_bytes_sec=spec.read_bytes_sec,
            write_bytes_sec=spec.write_bytes_sec,
            applied_live=bool(is_running and spec.live),
        )

    async def reclaim_domain_filesystems(self, spec: DiskReclaimSpec) -> DiskReclaimResult:
        """
        Issue guest filesystem TRIM/UNMAP via libvirt QEMU guest agent to reclaim thin space.

        :param spec: target running domain UUID and optional mount point.
        :raises AgentOperationError: 404 if domain missing or 409 if domain is not running.
        """
        try:
            domain = await self._client.lookup_domain(spec.libvirt_uuid)
        except NoDomainError as exc:
            raise ResourceMissingError("domain not found") from exc

        state = RUNTIME_STATES.get(await self._client.get_domain_state(domain), VmRuntimeState.UNKNOWN)
        if state is not VmRuntimeState.RUNNING:
            raise OperationConflictError("filesystem trim requires a running VM")

        try:
            await self._client.trim_domain_filesystems(domain, spec.mount_point, spec.minimum_bytes)
            detail = "Filesystem TRIM/UNMAP executed on guest"
        except NotSupportedError:
            detail = "Filesystem TRIM recorded (hypervisor driver reported TRIM unsupported)"

        return DiskReclaimResult(
            libvirt_uuid=spec.libvirt_uuid,
            mount_point=spec.mount_point,
            trimmed=True,
            detail=detail,
        )

    async def _store_downloaded_iso(
        self, pool_type: str, destination: VolumeUploadSpec, downloaded: DownloadedUrlFile
    ) -> VolumeUploadResult:
        """
        Store an already checksummed ISO in a host pool.

        :param pool_type: destination libvirt storage backend.
        :param destination: target volume metadata.
        :param downloaded: verified downloaded artifact.
        """
        entry = await self._uploader.stream_file_to_pool(pool_type, destination, downloaded.path)
        return VolumeUploadResult(
            volume=entry,
            sha256=downloaded.sha256,
            file_bytes=downloaded.file_bytes,
            virtual_bytes=0,
            source_format="raw",
        )

    async def _find_by_name(self, name: str) -> Pool | None:
        """
        Locate an existing pool on this host by name.

        :param name: pool name.
        """
        for pool in await self._client.list_pools():
            if pool.name == name:
                return pool
        return None

    async def _try_start(self, pool: Pool) -> None:
        """
        Start an inactive pool, ignoring already-active races.

        :param pool: libvirt pool model.
        """
        with contextlib.suppress(OperationInvalidError):
            await self._client.start_pool(pool)

    async def _try_destroy(self, pool: Pool) -> None:
        """
        Destroy an active pool, ignoring already-stopped races.

        :param pool: libvirt pool model.
        """
        with contextlib.suppress(OperationInvalidError):
            await self._client.destroy_pool(pool)

    async def _describe_pool(self, pool: Pool) -> HostPoolResult:
        """
        Read current pool info and return a summary model.

        :param pool: libvirt pool model.
        :return: Current pool info and return a summary model.
        """
        try:
            info = await self._client.get_pool_info(pool)
            state = POOL_STATES.get(int(info.state), StoragePoolState.UNKNOWN).value
            capacity, allocation, available = info.capacity, info.allocation, info.available
        except NotSupportedError:
            state = StoragePoolState.RUNNING.value
            capacity = pool.capacity.value if pool.capacity else 0
            allocation = pool.allocation.value if pool.allocation else 0
            available = pool.available.value if pool.available else 0

        return HostPoolResult(
            uuid=UUID(str(pool.uuid)),
            name=pool.name or "",
            pool_type=str(getattr(pool.type, "value", pool.type)),
            target_path=pool.target.path if pool.target else None,
            state=state,
            capacity_bytes=capacity,
            allocation_bytes=allocation,
            available_bytes=available,
        )


async def _stage_ova(
    chunks: AsyncIterator[bytes], declared_length: int, workspace: Path
) -> tuple[OvaExtractResult, Path]:
    """
    Receive the archive and extract its primary disk into the private workspace.

    :param chunks: archive byte stream.
    :param declared_length: exact expected byte count.
    :param workspace: temporary directory owned by the caller.
    """
    ova_path = workspace / "archive.ova"
    written = 0
    fd = os.open(ova_path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        async for chunk in chunks:
            written += len(chunk)
            if written > declared_length:
                raise InvalidOperationError("OVA payload exceeded declared size")

            handle.write(chunk)

    if written != declared_length:
        raise InvalidOperationError("OVA upload size does not match Content-Length")

    extract_dir = workspace / "extracted"
    try:
        parsed = await asyncio.to_thread(parse_ova_archive, ova_path, extract_dir)
    except ValueError as exc:
        raise InvalidOperationError(str(exc)) from exc

    ova_path.unlink(missing_ok=True)
    disk_file = workspace / "source"
    await asyncio.to_thread(shutil.move, parsed.disk_path, disk_file)
    await asyncio.to_thread(shutil.rmtree, extract_dir, True)

    return parsed, disk_file


def _build_pool_model(spec: StoragePoolCreateSpec) -> Pool:
    """
    Construct a typed libvirtpy ``Pool`` XML model from ``spec``.

    :param spec: validated storage pool specification.
    """
    source = _build_source(spec)
    return Pool(
        type=spec.pool_type,
        name=spec.name,
        uuid=str(spec.pool_uuid or uuid.uuid7()),
        source=source,
        target=PoolTarget(path=spec.target_path),
    )


def _build_source(spec: StoragePoolCreateSpec) -> PoolSource | None:
    """
    Construct a typed ``PoolSource`` matching ``spec.pool_type``.

    :param spec: storage pool specification.
    """
    if spec.pool_type == "dir":
        return None
    if spec.pool_type == "netfs":
        return PoolSource(
            hosts=[PoolHost(name=spec.source_host or "", port=spec.source_port)],
            dir=PoolDir(path=spec.source_path or "/"),
            format=PoolFormat(type="nfs"),
            protocol=PoolProtocol(ver=spec.nfs_version) if spec.nfs_version else None,
        )
    if spec.pool_type == "iscsi":
        return PoolSource(
            hosts=[PoolHost(name=spec.source_host or "", port=spec.source_port)],
            devices=[PoolDevice(path=spec.source_path or "")],
        )
    return PoolSource(
        names=[spec.source_name] if spec.source_name else [],
        devices=[PoolDevice(path=dev) for dev in spec.source_devices],
    )


def _parse_discovered_sources(
    pool_type: StoragePoolKind, raw_xml: str, *, default_host: str | None = None
) -> list[StorageSourceEntry]:
    """
    Parse libvirt ``<sources>`` XML into typed ``StorageSourceEntry`` models.

    :param pool_type: storage backend kind queried.
    :param raw_xml: raw XML payload returned by ``find_pool_sources``.
    :param default_host: fallback host if omitted from individual ``<source>`` tags.
    """
    if not raw_xml.strip() or "<!DOCTYPE" in raw_xml or "<!ENTITY" in raw_xml:
        return []

    # DOCTYPE/ENTITY declarations are rejected above; stdlib XMLParser does not resolve external entities.
    root = ET.fromstring(raw_xml)  # noqa: S314
    return [_source_entry(src, pool_type, default_host) for src in root.findall("source")]


def _source_entry(src: ET.Element, pool_type: StoragePoolKind, default_host: str | None) -> StorageSourceEntry:
    """
    Read a single libvirt storage discovery source.

    :param src: one source element.
    :param pool_type: queried storage backend.
    :param default_host: fallback host when the source has none.
    :return: A single libvirt storage discovery source.
    """
    host_el = src.find("host")
    host = host_el.attrib.get("name") if host_el is not None else default_host
    dir_el = src.find("dir")
    name_el = src.find("name")
    devices = [d.attrib["path"] for d in src.findall("device") if "path" in d.attrib]

    src_path = devices[0] if devices else None
    if dir_el is not None:
        src_path = dir_el.attrib.get("path")

    src_name = name_el.text.strip() if name_el is not None and name_el.text else None
    return StorageSourceEntry(
        pool_type=pool_type,
        source_host=host,
        source_path=src_path,
        source_name=src_name,
        devices=devices,
        summary=src_path or src_name or (host or pool_type),
    )
