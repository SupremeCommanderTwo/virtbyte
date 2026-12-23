"""
Live and offline snapshot operations.
"""

from dataclasses import dataclass
from typing import Final
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.rpc.errors import (
    InvalidArgumentError,
    NoSnapshotError,
    NotSupportedError,
    OperationInvalidError,
)
from libvirtpy.xml.domain import Domain
from libvirtpy.xml.snapshot import Snapshot
from libvirtpy.xml.snapshot.snapshot import FileSnapshotDisk, SnapshotDisk, SnapshotDisks, SnapshotMemory

from virtbyte_agent.collectors.hypervisor import RUNTIME_STATES
from virtbyte_agent.domain.hardware import volume_names
from virtbyte_agent.services.guest_storage import (
    find_domain,
    require_stopped,
    source_names,
)
from virtbyte_agent.services.responses import done, failed
from virtbyte_contracts.commands import (
    CommandKind,
    CommandRequest,
    CommandResponse,
)
from virtbyte_contracts.observation import VmRuntimeState

__all__ = ["SnapshotHandler"]
SNAPSHOT_PREFIX: Final[str] = "vbsnap-"


@dataclass(slots=True)
class SnapshotHandler:
    """
    Guard snapshot operations against unapproved pools and foreign disks.
    """

    _client: AsyncLibvirtClient
    _pools: frozenset[UUID]
    _snapshots: bool
    _online_ops: bool

    async def snapshot(self, request: CommandRequest) -> CommandResponse:
        """
        Handle offline snapshots and explicitly enabled live snapshots, excluding CD-ROMs.

        :param request: a snapshot command.
        :return: The command outcome and any failure reason.
        """
        spec = request.snapshot
        if spec is None or spec.storage_pool_uuid not in self._pools:
            return failed(request, "not-approved", "the pool is not approved here")
        if not self._snapshots:
            return failed(request, "refused", "snapshots are not enabled on this host")
        if (spec.live or spec.include_memory) and not self._online_ops:
            return failed(request, "refused", "live snapshots require allow_online_ops on this host")

        domain = await find_domain(self._client, request.libvirt_uuid)
        if domain is None:
            return failed(request, "missing", "the domain does not exist")
        if not spec.live:
            refusal = await require_stopped(self._client, request, domain)
            if refusal is not None:
                return refusal

        names = volume_names(request.vm_id, spec.data_disk_count, seed=spec.has_seed)
        allowed = set(names) | {f"virtbyte-{request.vm_id}-iso.iso"} | {d.volume_name for d in spec.attached_disks}
        if not source_names(domain) <= allowed:
            return failed(request, "foreign-disk", "the domain uses a foreign disk")
        return await self._snapshot_effect(request, spec.snapshot_id, domain)

    async def _snapshot_effect(self, request: CommandRequest, snapshot_id: UUID, domain: Domain) -> CommandResponse:
        """
        Perform the snapshot operation, mapping libvirt's refusals to a failure.

        :param request: the command.
        :param snapshot_id: the platform's snapshot identity.
        :param domain: the stopped or live platform-made domain.
        :return: The command outcome and any failure reason.
        """
        name = f"{SNAPSHOT_PREFIX}{snapshot_id}"
        try:
            known = await self._has_snapshot(request.libvirt_uuid, name)
            if request.kind is CommandKind.SNAPSHOT_CREATE:
                return await self._take(request, domain, name, known=known)
            if request.kind is CommandKind.SNAPSHOT_REVERT:
                return await self._revert(request, name, known=known)
            return await self._drop(request, name, known=known)
        except (NotSupportedError, InvalidArgumentError, OperationInvalidError) as error:
            return failed(request, "unsupported", f"libvirt refused: {error}")

    async def _take(self, request: CommandRequest, domain: Domain, name: str, *, known: bool) -> CommandResponse:
        """
        Create the snapshot (offline or live with optional memory) unless an earlier attempt already did.

        :param request: the command.
        :param domain: the domain.
        :param name: the snapshot's libvirt name.
        :param known: whether libvirt already has it.
        :return: The command outcome and any failure reason.
        """
        spec = request.snapshot
        include_mem = spec is not None and spec.include_memory
        if not known:
            disks = SnapshotDisks(disks=_snapshot_disks(domain))
            memory = SnapshotMemory(snapshot="internal") if include_mem else None
            await self._create_snapshot_with_quiesce(
                request.libvirt_uuid,
                domain,
                Snapshot(name=name, memory=memory, disks=disks),
                quiesce=bool(spec and spec.quiesce),
            )
        state = RUNTIME_STATES.get(await self._client.get_domain_state(domain), VmRuntimeState.STOPPED)
        return done(request, "snapshot-created", state)

    async def _create_snapshot_with_quiesce(
        self,
        libvirt_uuid: UUID,
        domain: Domain,
        snapshot: Snapshot,
        *,
        quiesce: bool,
    ) -> None:
        """
        Freeze filesystems via QEMU guest agent when requested on a running domain before snapshotting.

        :param libvirt_uuid: domain libvirt UUID.
        :param domain: parsed domain object.
        :param snapshot: libvirtpy snapshot model.
        :param quiesce: whether to freeze/thaw filesystems around snapshot creation.
        """
        state = RUNTIME_STATES.get(await self._client.get_domain_state(domain), VmRuntimeState.STOPPED)
        froze = False
        if quiesce and state is VmRuntimeState.RUNNING:
            await self._client.freeze_domain_filesystems(domain)
            froze = True
        try:
            await self._client.create_domain_snapshot(libvirt_uuid, snapshot)
        finally:
            if froze:
                await self._client.thaw_domain_filesystems(domain)

    async def _revert(self, request: CommandRequest, name: str, *, known: bool) -> CommandResponse:
        """
        Return the stopped VM to a snapshot; it must exist.

        :param request: the command.
        :param name: the snapshot's libvirt name.
        :param known: whether libvirt has it.
        :return: The stopped VM to a snapshot; it must exist.
        """
        if not known:
            return failed(request, "missing", "the snapshot does not exist")
        await self._client.revert_domain_snapshot(request.libvirt_uuid, name)
        return done(request, "reverted", VmRuntimeState.STOPPED)

    async def _drop(self, request: CommandRequest, name: str, *, known: bool) -> CommandResponse:
        """
        Delete a snapshot; one that is already gone is a success.

        :param request: the command.
        :param name: the snapshot's libvirt name.
        :param known: whether libvirt has it.
        :return: The command outcome and any failure reason.
        """
        if known:
            await self._client.delete_domain_snapshot(request.libvirt_uuid, name)
        return done(request, "snapshot-deleted", VmRuntimeState.STOPPED)

    async def _has_snapshot(self, libvirt_uuid: UUID, name: str) -> bool:
        """
        Tell whether libvirt has a snapshot of this name.

        :param libvirt_uuid: the guest.
        :param name: the snapshot's libvirt name.
        """
        try:
            await self._client.lookup_domain_snapshot(libvirt_uuid, name)
        except NoSnapshotError:
            return False
        return True


def _snapshot_disks(domain: Domain) -> list[SnapshotDisk]:
    """
    Describe which disks a snapshot covers: qcow2 disks, never the seed CD-ROM.

    :param domain: the domain.
    :return: Which disks a snapshot covers: qcow2 disks, never the seed CD-ROM.
    """
    disks = domain.devices.disks if domain.devices else []
    return [
        FileSnapshotDisk(name=disk.target.dev, snapshot="no" if disk.device == "cdrom" else "internal")
        for disk in disks
        if disk.target is not None
    ]
