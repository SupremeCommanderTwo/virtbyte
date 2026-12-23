"""
Resolve ISO media and change only a guest's installation CD-ROM.
"""

import hashlib
import re
from pathlib import Path
from typing import Final
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.rpc.errors import (
    ErrorNumber,
    LibvirtError,
    NoStoragePoolError,
    NoStorageVolumeError,
    OperationInvalidError,
)
from libvirtpy.xml._shared.storage import Capacity
from libvirtpy.xml.domain import Domain
from libvirtpy.xml.domain.devices.disk import FileDisk
from libvirtpy.xml.domain.storage_source import FileSource
from libvirtpy.xml.storage import Volume
from libvirtpy.xml.storage.volume import VolumeFormat, VolumeTarget

from virtbyte_agent.collectors.hypervisor import RUNTIME_STATES
from virtbyte_agent.domain.hardware import build_iso_device
from virtbyte_agent.domain.optical_media import (
    AFFECT_CONFIG,
    AFFECT_LIVE,
    MODIFY_FORCE,
    has_scsi_controller,
    installation_drive,
)
from virtbyte_agent.integrations.image_cache import ImageCache
from virtbyte_agent.integrations.streaming import read_chunks
from virtbyte_agent.services.guest_storage import find_domain, pool_has_volume
from virtbyte_agent.services.responses import done, failed, retryable
from virtbyte_contracts.commands import CommandRequest, CommandResponse, ConfigureSpec
from virtbyte_contracts.observation import VmRuntimeState
from virtbyte_contracts.storage import IsoSource

__all__ = ["IsoMedia"]

COPY_CHUNK: Final[int] = 1 << 20


class IsoMedia:
    """
    Manage the installation drive and its private ISO copies independently of other VM hardware.
    """

    def __init__(self, client: AsyncLibvirtClient, pools: frozenset[UUID], cache: ImageCache | None) -> None:
        """
        Create the handler.

        :param client: libvirt connection.
        :param pools: approved storage pools where VM-owned media can reside.
        :param cache: verified artifact cache for media from another host or the backend store.
        """
        self._client = client
        self._pools = pools
        self._cache = cache

    async def change(self, request: CommandRequest, spec: ConfigureSpec) -> CommandResponse:
        """
        Update the CD-ROM in the live and persistent definitions without redefining the VM.

        :param request: media-only configure command.
        :param spec: target ISO and storage pool.
        :return: The command outcome and any failure reason.
        """
        domain = await find_domain(self._client, request.libvirt_uuid)
        if domain is None:
            return failed(request, "missing", "the domain does not exist")

        state = RUNTIME_STATES.get(await self._client.get_domain_state(domain), VmRuntimeState.UNKNOWN)
        if state not in (VmRuntimeState.RUNNING, VmRuntimeState.PAUSED, VmRuntimeState.STOPPED):
            return failed(request, "invalid-state", f"the guest is {state.value}")

        drive = installation_drive(domain)
        if drive is not None and (not isinstance(drive, FileDisk) or drive.device != "cdrom"):
            return failed(request, "mismatch", "the installation drive is not a file-backed CD-ROM")

        if not await self._client.is_domain_persistent(domain):
            return failed(request, "refused", "the domain must have a persistent definition")

        active = state is not VmRuntimeState.STOPPED
        if drive is None and spec.iso is not None and active and not has_scsi_controller(domain):
            return failed(
                request, "cdrom-missing", "the VM needs a CD-ROM drive; configure its hardware once while stopped"
            )

        path = await self.prepare(request, spec, domain)
        if isinstance(path, CommandResponse):
            return path

        try:
            await self._change_drive(domain, drive, path, active)
        except LibvirtError as error:
            if not active or drive is None or error.code != ErrorNumber.OPERATION_FAILED:
                raise

            observed = await self._client.lookup_domain(request.libvirt_uuid)
            if _media_path(observed) != _media_path(domain):
                raise

            return failed(
                request,
                "iso-change-refused",
                "Libvirt could not change the CD-ROM media. Eject or unmount the disc inside the guest, "
                "or shut down the VM and try again.",
            )

        observed = await self._client.lookup_domain(request.libvirt_uuid)
        if _media_path(observed) != path:
            return retryable(request, "iso-unconfirmed", "libvirt did not confirm the requested CD-ROM media")

        await self.remove_unused(request.vm_id, spec.storage_pool_uuid, path)
        state = RUNTIME_STATES.get(await self._client.get_domain_state(observed), VmRuntimeState.UNKNOWN)
        return done(request, "iso-changed", state)

    async def prepare(
        self, request: CommandRequest, spec: ConfigureSpec, domain: Domain
    ) -> str | CommandResponse | None:
        """
        Resolve the ISO to a local volume before changing the drive.

        :param request: configure command.
        :param spec: requested media and approved destination pool.
        :param domain: current domain XML, used to identify an already inserted private volume.
        :return: The ISO to a local volume before changing the drive.
        """
        iso = spec.iso
        if iso is None:
            return None

        if (
            iso.pool_uuid is not None
            and iso.volume_name is not None
            and await pool_has_volume(self._client, iso.pool_uuid, iso.volume_name)
        ):
            return await self._client.get_pool_volume_path(iso.pool_uuid, iso.volume_name)

        if self._cache is None or self._cache.verified_size(iso.sha256) != iso.file_bytes:
            return retryable(request, "iso-missing", "the ISO is not in the agent cache")

        # Never overwrite the previous medium while QEMU may still be reading it.
        name = f"virtbyte-{request.vm_id}-iso-{iso.sha256}.iso"
        pool = spec.storage_pool_uuid
        try:
            await self._client.lookup_pool_volume(pool, name)
        except NoStorageVolumeError:
            pass
        else:
            path = await self._client.get_pool_volume_path(pool, name)
            if _media_path(domain) == path or await self._verified_copy(pool, name, iso):
                return path
            await self._client.delete_pool_volume(pool, name)

        volume = Volume(
            type="file",
            name=name,
            capacity=Capacity(value=iso.file_bytes, unit="bytes"),
            target=VolumeTarget(format=VolumeFormat(type="raw")),
        )
        await self._client.create_pool_volume(pool, volume)
        stream = await self._client.upload_pool_volume(pool, name, 0, iso.file_bytes)
        try:
            with self._cache.path(iso.sha256).open("rb") as handle:
                for block in iter(lambda: handle.read(COPY_CHUNK), b""):
                    await stream.write(block)
        finally:
            await stream.close()
        return await self._client.get_pool_volume_path(pool, name)

    async def remove_unused(self, vm_id: UUID, pool: UUID, keep_path: str | None) -> None:
        """
        Remove superseded private media only after a domain change has succeeded.

        :param vm_id: owning VM, whose private volume names are reserved.
        :param pool: current approved root storage pool.
        :param keep_path: selected media, which must stay available for subsequent boots.
        """
        pattern = re.compile(rf"virtbyte-{vm_id}-iso(?:-[0-9a-f]{{64}})?\.iso")
        keep_name = Path(keep_path).name if keep_path is not None else None
        for candidate in self._pools | {pool}:
            try:
                volumes = await self._client.list_pool_volumes(candidate)
            except NoStoragePoolError, OperationInvalidError:
                continue

            for volume in volumes:
                if volume.name == keep_name or not pattern.fullmatch(volume.name):
                    continue
                try:
                    await self._client.delete_pool_volume(candidate, volume.name)
                except NoStorageVolumeError:
                    continue

    async def _change_drive(self, domain: Domain, drive: FileDisk | None, path: str | None, active: bool) -> None:
        """
        Update or attach the installation drive using the correct live/config flags.

        :param domain: Persistent VM definition.
        :param drive: Existing validated file-backed drive, if present.
        :param path: Verified ISO volume path, or None to eject media.
        :param active: Whether the VM is currently running or paused.
        :return: None after the libvirt device operation.
        """
        flags = AFFECT_CONFIG | AFFECT_LIVE if active else AFFECT_CONFIG
        if drive is not None:
            replacement = drive.model_copy(update={"source": FileSource(file=path) if path is not None else None})
            if active:
                flags |= MODIFY_FORCE
            await self._client.update_domain_device(domain, replacement, flags=flags)
        elif path is not None:
            media = build_iso_device(path, bus="scsi" if active else "sata")
            await self._client.attach_domain_device(domain, media, flags=flags)

    async def _verified_copy(self, pool: UUID, name: str, iso: IsoSource) -> bool:
        """
        Verify a private volume left by an interrupted delivery before reusing it.

        :param pool: destination pool.
        :param name: generated ISO volume name.
        :param iso: verified artifact descriptor.
        """
        digest = hashlib.sha256()
        size = 0
        stream = await self._client.download_pool_volume(pool, name)
        try:
            async for block in read_chunks(stream.read, COPY_CHUNK):
                digest.update(block)
                size += len(block)
                if size > iso.file_bytes:
                    return False
        finally:
            await stream.close()
        return size == iso.file_bytes and digest.hexdigest() == iso.sha256


def _media_path(domain: Domain) -> str | None:
    """
    Identify the current installation ISO file, if present.

    :param domain: current typed domain XML.
    """
    disk = installation_drive(domain)
    if isinstance(disk, FileDisk) and disk.source is not None:
        return disk.source.file or None
    return None
