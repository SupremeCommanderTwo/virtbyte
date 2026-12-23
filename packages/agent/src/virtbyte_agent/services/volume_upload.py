"""
Volume upload, validation, streaming and inspection.
"""

import asyncio
import contextlib
import hashlib
import re
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Final
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.errors import LibvirtPyError
from libvirtpy.rpc.errors import NoStorageVolumeError
from libvirtpy.rpc.stream import AsyncRemoteStream
from libvirtpy.xml._shared.storage import Capacity
from libvirtpy.xml.storage.pool import Pool
from libvirtpy.xml.storage.volume import Volume, VolumeFormat, VolumeTarget

from virtbyte_agent.domain.operation_errors import (
    InvalidOperationError,
    UploadValidationError,
)
from virtbyte_agent.integrations.image_validator import ValidatedDiskImage, validate_and_normalize_image
from virtbyte_contracts.storage import (
    VolumeEntry,
    VolumeFormatKind,
    VolumeUploadResult,
    VolumeUploadSpec,
)

__all__ = ["SAFE_VOLUME_RE", "VolumeUploader"]
VOLUME_STREAM_BLOCK: Final[int] = 1 << 20
SAFE_VOLUME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
VOLUME_TYPES: dict[int, str] = {
    0: "file",
    1: "block",
    2: "dir",
    3: "network",
    4: "netdir",
    5: "ploop",
}


class VolumeUploader:
    """
    Transfer bytes into libvirt storage volumes.
    """

    def __init__(self, client: AsyncLibvirtClient, work_dir: Path | None) -> None:
        """
        Use the host connection and configured staging directory.

        :param client: libvirt connection.
        :param work_dir: optional staging directory.
        """
        self._client = client
        self._work_dir = work_dir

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
        if not SAFE_VOLUME_RE.match(spec.volume_name):
            raise InvalidOperationError("invalid volume name")

        pool = await self._client.lookup_pool(spec.pool_uuid)
        if spec.validate_image:
            return await self._upload_validated_image(pool, spec, chunks)

        return await self._upload_raw_stream(pool, spec, chunks)

    async def describe_volume(self, pool_uuid: UUID, volume: Volume) -> VolumeEntry:
        """
        Inspect volume info and path without failing on missing optional fields.

        :param pool_uuid: owning libvirt pool UUID.
        :param volume: libvirt volume model.
        """
        name = volume.name or ""
        vol_type: str | None
        try:
            info = await self._client.get_pool_volume_info(pool_uuid, name)
            vol_type = VOLUME_TYPES.get(int(info.type), "unknown")
            capacity = info.capacity
            allocation = info.allocation
        except LibvirtPyError:
            vol_type = volume.type
            capacity = volume.capacity.value if volume.capacity else 0
            allocation = volume.allocation.value if volume.allocation else 0

        path: str | None
        try:
            path = await self._client.get_pool_volume_path(pool_uuid, name)
        except LibvirtPyError:
            path = volume.target.path if volume.target else None

        fmt = volume.target.format.type if volume.target and volume.target.format else None
        return VolumeEntry(
            name=name,
            path=path,
            volume_type=vol_type,
            format=fmt,
            capacity_bytes=capacity,
            allocation_bytes=allocation,
        )

    async def stream_file_to_pool(
        self,
        pool_type: str,
        spec: VolumeUploadSpec,
        local_path: Path,
    ) -> VolumeEntry:
        """
        Replace any existing volume of ``volume_name`` and stream ``local_path`` into ``pool_uuid``.

        :param pool_type: libvirt storage pool type string.
        :param spec: destination, declared length and upload validation options.
        :param local_path: validated source artifact file on the agent host.
        """
        with contextlib.suppress(NoStorageVolumeError):
            await self._client.lookup_pool_volume(spec.pool_uuid, spec.volume_name)
            await self._client.delete_pool_volume(spec.pool_uuid, spec.volume_name)

        vol_model = _build_upload_volume_model(pool_type, spec.volume_name, spec.declared_length, spec.fmt)
        created = await self._client.create_pool_volume(spec.pool_uuid, vol_model)
        stream = await self._client.upload_pool_volume(spec.pool_uuid, spec.volume_name, 0, spec.declared_length)
        try:
            with local_path.open("rb") as handle:
                for block in iter(lambda: handle.read(VOLUME_STREAM_BLOCK), b""):
                    await stream.write(block)
            await stream.close()
        except BaseException:
            with contextlib.suppress(Exception):
                await stream.close()
            with contextlib.suppress(LibvirtPyError):
                await self._client.delete_pool_volume(spec.pool_uuid, spec.volume_name)
            raise

        with contextlib.suppress(LibvirtPyError):
            await self._client.refresh_pool(spec.pool_uuid)

        return await self.describe_volume(spec.pool_uuid, created)

    async def store_normalized_image(
        self, pool_type: str, spec: VolumeUploadSpec, normalized: ValidatedDiskImage
    ) -> VolumeUploadResult:
        """
        Store a validated normalized image and return its transfer metadata.

        :param pool_type: destination libvirt storage backend.
        :param spec: destination volume metadata.
        :param normalized: normalized image file and validation results.
        """
        destination = VolumeUploadSpec(spec.pool_uuid, spec.volume_name, normalized.file_bytes, "qcow2")
        entry = await self.stream_file_to_pool(pool_type, destination, normalized.path)
        src_fmt: VolumeFormatKind = "qcow2" if normalized.source_format == "qcow2" else "raw"
        return VolumeUploadResult(
            volume=entry,
            sha256=normalized.sha256,
            file_bytes=normalized.file_bytes,
            virtual_bytes=normalized.virtual_bytes,
            source_format=src_fmt,
        )

    async def _upload_raw_stream(
        self,
        pool: Pool,
        spec: VolumeUploadSpec,
        chunks: AsyncIterator[bytes],
    ) -> VolumeUploadResult:
        """
        Stream uploaded bytes directly into a libvirt storage pool volume and verify size and SHA-256.

        :param pool: resolved libvirt pool.
        :param spec: destination, declared length and upload validation options.
        :param chunks: incoming async byte iterator.
        """
        pool_type = str(getattr(pool.type, "value", pool.type))
        with contextlib.suppress(NoStorageVolumeError):
            await self._client.lookup_pool_volume(spec.pool_uuid, spec.volume_name)
            await self._client.delete_pool_volume(spec.pool_uuid, spec.volume_name)

        vol_model = _build_upload_volume_model(pool_type, spec.volume_name, spec.declared_length, spec.fmt)
        created = await self._client.create_pool_volume(spec.pool_uuid, vol_model)
        stream = await self._client.upload_pool_volume(spec.pool_uuid, spec.volume_name, 0, spec.declared_length)

        try:
            actual_sha, received = await _write_raw_stream(stream, chunks, spec)
        except BaseException:
            with contextlib.suppress(Exception):
                await stream.close()
            with contextlib.suppress(LibvirtPyError):
                await self._client.delete_pool_volume(spec.pool_uuid, spec.volume_name)
            raise

        with contextlib.suppress(LibvirtPyError):
            await self._client.refresh_pool(spec.pool_uuid)

        entry = await self.describe_volume(spec.pool_uuid, created)
        return VolumeUploadResult(
            volume=entry,
            sha256=actual_sha,
            file_bytes=received,
            virtual_bytes=0,
            source_format=spec.fmt,
        )

    async def _upload_validated_image(
        self,
        pool: Pool,
        spec: VolumeUploadSpec,
        chunks: AsyncIterator[bytes],
    ) -> VolumeUploadResult:
        """
        Validate/normalize a boot image on the agent host via ``qemu-img``, then stream into a pool volume.

        :param pool: resolved libvirt pool.
        :param spec: destination, declared length and upload validation options.
        :param chunks: incoming async byte iterator.
        """
        normalized, workspace = await validate_and_normalize_image(
            chunks, spec.declared_length, expected_sha256=spec.expected_sha256, work_root=self._work_dir
        )
        try:
            pool_type = str(getattr(pool.type, "value", pool.type))
            return await self.store_normalized_image(pool_type, spec, normalized)
        finally:
            await asyncio.to_thread(shutil.rmtree, workspace, True)


async def _write_raw_stream(
    stream: AsyncRemoteStream, chunks: AsyncIterator[bytes], spec: VolumeUploadSpec
) -> tuple[str, int]:
    """
    Write the declared payload, finish the remote stream, and verify its size and digest.

    :param stream: Open libvirt upload stream, whose failure cleanup belongs to the caller.
    :param chunks: Incoming upload data.
    :param spec: Declared byte length and optional SHA-256.
    :raises UploadValidationError: If the upload length or digest differs from the declaration.
    :return: Actual digest and number of bytes written.
    """
    digest = hashlib.sha256()
    received = 0
    async for chunk in chunks:
        received += len(chunk)
        if received > spec.declared_length:
            raise UploadValidationError("upload exceeds declared length")

        digest.update(chunk)
        await stream.write(chunk)

    await stream.close()
    actual_sha = digest.hexdigest()
    if received != spec.declared_length:
        raise UploadValidationError("upload ended before declared length")

    if spec.expected_sha256 is not None and actual_sha != spec.expected_sha256:
        raise UploadValidationError("uploaded bytes do not match SHA-256")

    return actual_sha, received


def _build_upload_volume_model(pool_type: str, volume_name: str, size_bytes: int, fmt: VolumeFormatKind) -> Volume:
    """
    Construct a typed ``libvirtpy`` ``Volume`` model for streaming uploads into ``pool_type``.

    :param pool_type: libvirt pool backend type string.
    :param volume_name: volume filename.
    :param size_bytes: declared allocation/capacity bytes.
    :param fmt: target format (``raw`` or ``qcow2``).
    """
    vol_fmt = None if pool_type in ("logical", "iscsi") else VolumeFormat(type=fmt)
    return Volume(
        type="block" if pool_type in ("logical", "iscsi") else "file",
        name=volume_name,
        capacity=Capacity(value=size_bytes, unit="bytes"),
        target=VolumeTarget(format=vol_fmt) if vol_fmt is not None else None,
    )
