"""
Guest state checks and volume discovery.
"""

import contextlib
from pathlib import Path
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.errors import LibvirtPyError
from libvirtpy.rpc.errors import (
    NoDomainError,
    NoStoragePoolError,
    NoStorageVolumeError,
)
from libvirtpy.xml.domain import Domain

from virtbyte_agent.collectors.hypervisor import RUNTIME_STATES
from virtbyte_agent.domain.hardware import ISO_TARGET
from virtbyte_agent.services.responses import failed
from virtbyte_contracts.commands import (
    AttachedDiskSpec,
    CommandRequest,
    CommandResponse,
)
from virtbyte_contracts.observation import VmRuntimeState

__all__ = ["attached_volume_paths", "find_domain", "pool_has_volume", "require_stopped", "source_names", "source_paths"]


async def attached_volume_paths(
    client: AsyncLibvirtClient, request: CommandRequest, disks: list[AttachedDiskSpec]
) -> list[str] | CommandResponse:
    """
    Resolve retained-volume paths in attachment slot order.

    :param client: Host libvirt connection.
    :param request: Command receiving a refusal for missing media.
    :param disks: Retained disk attachment specifications.
    :return: Ordered host paths, or a missing-volume command response.
    """
    paths: list[str] = []
    for disk in sorted(disks, key=lambda item: item.slot):
        try:
            await client.lookup_pool_volume(disk.pool_uuid, disk.volume_name)
            path = await client.get_pool_volume_path(disk.pool_uuid, disk.volume_name)
        except NoStorageVolumeError:
            return failed(request, "missing", f"attached volume {disk.volume_name} missing")

        paths.append(path)

    return paths


async def find_domain(client: AsyncLibvirtClient, libvirt_uuid: UUID) -> Domain | None:
    """
    Look up a domain, or ``None`` if libvirt has none.

    :param client: host libvirt connection.
    :param libvirt_uuid: the guest's UUID.
    """
    try:
        return await client.lookup_domain(libvirt_uuid)
    except NoDomainError:
        return None


async def require_stopped(
    client: AsyncLibvirtClient, request: CommandRequest, domain: Domain
) -> CommandResponse | None:
    """
    Refuse to touch a guest that is not powered off.

    :param client: host libvirt connection.
    :param request: the command.
    :param domain: its domain.
    """
    raw = await client.get_domain_state(domain)
    state = RUNTIME_STATES.get(raw, VmRuntimeState.UNKNOWN)
    if state is VmRuntimeState.STOPPED:
        return None
    return failed(request, "not-stopped", f"the guest is {state.value}")


async def pool_has_volume(client: AsyncLibvirtClient, pool_uuid: UUID, volume_name: str) -> bool:
    """
    Return whether ``pool_uuid`` is active on this host and contains ``volume_name``.

    Refreshes the pool once on volume miss so shared NFS pools notice files written on other hosts.

    :param client: host libvirt connection.
    :param pool_uuid: libvirt pool UUID.
    :param volume_name: volume filename inside the pool.
    :return: Whether ``pool_uuid`` is active on this host and contains ``volume_name``.
    """
    try:
        pool = await client.lookup_pool(pool_uuid)
        if not await client.is_pool_active(pool):
            return False
    except NoStoragePoolError:
        return False

    try:
        await client.lookup_pool_volume(pool_uuid, volume_name)
        return True
    except NoStorageVolumeError:
        with contextlib.suppress(LibvirtPyError):
            await client.refresh_pool(pool)

    try:
        await client.lookup_pool_volume(pool_uuid, volume_name)
    except NoStorageVolumeError:
        return False
    return True


def source_paths(domain: Domain) -> list[str]:
    """
    Return the host paths of a domain's managed disk files (excluding read-only CD-ROM ISO mounts).

    :param domain: the domain.
    :return: The host paths of a domain's managed disk files (excluding read-only CD-ROM ISO mounts).
    """
    disks = domain.devices.disks if domain.devices else []
    return [
        source.file
        for disk in disks
        if not (disk.device == "cdrom" and disk.target is not None and disk.target.dev == ISO_TARGET)
        and (source := getattr(disk, "source", None)) is not None
        and getattr(source, "file", None)
    ]


def source_names(domain: Domain) -> set[str]:
    """
    Return the file names of a domain's disks.

    :param domain: the domain.
    :return: The file names of a domain's disks.
    """
    return {Path(path).name for path in source_paths(domain)}
