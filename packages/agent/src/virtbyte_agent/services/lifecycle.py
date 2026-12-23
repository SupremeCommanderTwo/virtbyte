"""
Reconfigure, delete and clean up VMs the platform created.

Everything here acts only on a domain and volumes the platform made: the volume names
are derived from the VM's identity, a domain that references any other disk is left
alone, and live operations require explicit approval. Each step looks at what exists first, so
a command resent after a crash finishes the work instead of failing on it.
"""

import asyncio
import contextlib
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.rpc.errors import (
    NoNetworkError,
    NoStorageVolumeError,
    NotSupportedError,
    OperationInvalidError,
)
from libvirtpy.xml._shared.storage import Capacity
from libvirtpy.xml.domain import Domain
from libvirtpy.xml.storage import Volume
from libvirtpy.xml.storage.volume import VolumeFormat, VolumeTarget

from virtbyte_agent.collectors.hypervisor import RUNTIME_STATES
from virtbyte_agent.domain.hardware import (
    ISO_TARGET,
    ExtraInterface,
    Layout,
    Paths,
    build_disk_device,
    build_domain,
    validate_layout_hardware,
    volume_names,
)
from virtbyte_agent.integrations.backup_store import BackupError, BackupStore
from virtbyte_agent.integrations.image_cache import ImageCache
from virtbyte_agent.integrations.ova_store import OvaError, OvaStore
from virtbyte_agent.integrations.streaming import read_chunks
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.guest_storage import (
    attached_volume_paths,
    find_domain,
    require_stopped,
    source_names,
    source_paths,
)
from virtbyte_agent.services.iso_media import IsoMedia
from virtbyte_agent.services.online_ops import OnlineOpsHandler
from virtbyte_agent.services.resilience import ResilienceHandler
from virtbyte_agent.services.responses import done, failed
from virtbyte_agent.services.snapshots import SnapshotHandler
from virtbyte_contracts.agent import (
    CAPABILITY_BACKUP,
    CAPABILITY_CLEANUP,
    CAPABILITY_CONFIGURE,
    CAPABILITY_DELETE,
    CAPABILITY_FAULT_TOLERANCE,
    CAPABILITY_HARDWARE,
    CAPABILITY_ISO_HOTSWAP,
    CAPABILITY_LIVE_MIGRATION,
    CAPABILITY_ONLINE_OPS,
    CAPABILITY_RETAINED_DISKS,
    CAPABILITY_SNAPSHOT,
)
from virtbyte_contracts.commands import (
    BackupSpec,
    CommandKind,
    CommandOutcome,
    CommandRequest,
    CommandResponse,
    ConfigureSpec,
    DeletePolicy,
    DiskMoveSpec,
)
from virtbyte_contracts.observation import VmRuntimeState

__all__ = ["Lifecycle", "LifecyclePermissions", "LifecyclePolicy", "LifecycleStores"]

COPY_CHUNK: Final[int] = 1 << 20
UNDEFINE_NVRAM: Final[int] = 4
UNDEFINE_SNAPSHOTS_METADATA: Final[int] = 2

_PLATFORM_VOLUME_RE = re.compile(r"^virtbyte-[0-9a-f-]+-(root|data[0-9]+)\.qcow2$")


@dataclass(frozen=True, slots=True, kw_only=True)
class LifecyclePermissions:
    """
    Host opt-ins for operations that can modify or remove a guest.
    """

    allow_delete: bool
    allow_cleanup: bool
    allow_snapshots: bool = False
    allow_online_ops: bool = False
    allow_live_migration: bool = False
    allow_fault_tolerance: bool = False


@dataclass(frozen=True, slots=True)
class LifecyclePolicy:
    """
    The resources and operations explicitly approved on this host.
    """

    pools: frozenset[UUID]
    permissions: LifecyclePermissions
    networks: frozenset[UUID] | None = None


@dataclass(frozen=True, slots=True)
class LifecycleStores:
    """
    Optional stores used for lifecycle artifacts.
    """

    backup_store: BackupStore | None = None
    ova_store: OvaStore | None = None
    image_cache: ImageCache | None = None


@dataclass(frozen=True, slots=True)
class ResolvedLayout:
    """
    Resolved paths and interfaces for rebuilding an owned domain.
    """

    attached_paths: list[str]
    extra_interfaces: list[ExtraInterface]
    iso_path: str | None = None
    source_overrides: dict[str, str] | None = None


class Lifecycle:
    """
    Runs the commands that change or remove an existing, platform-made VM.
    """

    def __init__(
        self,
        client: AsyncLibvirtClient,
        policy: LifecyclePolicy,
        *,
        journal: CommandJournal | None = None,
        stores: LifecycleStores = LifecycleStores(),
    ) -> None:
        """
        Create the handler.

        :param client: the libvirt connection, with write access.
        :param policy: approved host resources and operation permissions.
        :param journal: shared disk ownership and cleanup fence journal.
        :param stores: optional backup, OVA and verified image stores.
        """
        permissions = policy.permissions
        self._client = client
        self._pools = policy.pools
        self._delete = permissions.allow_delete
        self._cleanup = permissions.allow_cleanup

        self._snapshot_handler = SnapshotHandler(
            client, policy.pools, permissions.allow_snapshots, permissions.allow_online_ops
        )
        self._snapshots = permissions.allow_snapshots
        self._online_ops = permissions.allow_online_ops
        self._online = OnlineOpsHandler(client, policy.pools, policy.networks)

        self._resilience = ResilienceHandler(
            client,
            policy.pools,
            allow_live_migration=permissions.allow_live_migration,
            allow_fault_tolerance=permissions.allow_fault_tolerance,
        )
        self._live_migration = permissions.allow_live_migration
        self._fault_tolerance = permissions.allow_fault_tolerance

        self._networks = policy.networks
        self._journal = journal

        self._backups = stores.backup_store
        self._ova = stores.ova_store
        self._iso_media = IsoMedia(client, policy.pools, stores.image_cache)

    def bind_journal(self, journal: CommandJournal) -> None:
        """
        Attach the command journal when constructed outside the agent lifespan.

        :param journal: the shared command journal.
        """
        if self._journal is None:
            self._journal = journal

    @property
    def capabilities(self) -> list[str]:
        """
        What this host's operator has allowed.
        """
        granted = [CAPABILITY_CONFIGURE, CAPABILITY_HARDWARE, CAPABILITY_RETAINED_DISKS]
        if self._delete:
            granted.append(CAPABILITY_DELETE)
        if self._cleanup:
            granted.append(CAPABILITY_CLEANUP)
        if self._snapshots:
            granted.append(CAPABILITY_SNAPSHOT)

        if self._backups is not None:
            granted.append(CAPABILITY_BACKUP)
        if self._online_ops:
            granted.extend((CAPABILITY_ONLINE_OPS, CAPABILITY_ISO_HOTSWAP))
        if self._live_migration:
            granted.append(CAPABILITY_LIVE_MIGRATION)
        if self._fault_tolerance:
            granted.append(CAPABILITY_FAULT_TOLERANCE)
        return granted

    async def configure(self, request: CommandRequest) -> CommandResponse:
        """
        Redefine a stopped VM from its target configuration.

        :param request: a CONFIGURE command.
        :return: The command outcome and any failure reason.
        """
        spec = request.configure
        if spec is None or spec.storage_pool_uuid not in self._pools:
            return failed(request, "not-approved", "the pool is not approved here")
        if spec.iso_only:
            if not self._online_ops:
                return failed(request, "refused", "live ISO media changes are not enabled on this host")
            return await self._iso_media.change(request, spec)
        return await self._configure_stopped(request, spec)

    async def delete(self, request: CommandRequest) -> CommandResponse:
        """
        Remove a stopped VM's definition and, by policy, its owned volumes.

        :param request: a DELETE command.
        :return: The command outcome and any failure reason.
        """
        spec = request.delete
        if spec is None or spec.storage_pool_uuid not in self._pools:
            return failed(request, "not-approved", "the pool is not approved here")
        if not self._delete:
            return failed(request, "refused", "deletion is not enabled on this host")

        names = volume_names(request.vm_id, spec.data_disk_count, seed=spec.has_seed)
        iso_name = f"virtbyte-{request.vm_id}-iso.iso"
        allowed = set(names) | {iso_name} | {d.volume_name for d in spec.attached_disks}
        domain = await find_domain(self._client, request.libvirt_uuid)
        if domain is not None:
            refusal = await self._undefine(request, domain, allowed)
            if refusal is not None:
                return refusal

        if spec.policy is DeletePolicy.DELETE_OWNED:
            await self._remove_owned_volumes(spec.storage_pool_uuid, names, spec.owned_disk_pools)
            await self._iso_media.remove_unused(request.vm_id, spec.storage_pool_uuid, None)
        if self._journal is not None:
            await asyncio.to_thread(self._journal.detach_vm_disks, request.vm_id)
        if spec.policy is DeletePolicy.DELETE_OWNED:
            return done(request, "deleted")
        return done(request, "retained")

    async def cleanup(self, request: CommandRequest) -> CommandResponse:
        """
        Remove the retained volumes of a VM that is already gone.

        :param request: a CLEANUP command.
        :return: The command outcome and any failure reason.
        """
        spec = request.cleanup
        if spec is None or spec.storage_pool_uuid not in self._pools:
            return failed(request, "not-approved", "the pool is not approved here")
        if not self._cleanup:
            return failed(request, "refused", "cleanup is not enabled on this host")
        if self._journal is not None and await asyncio.to_thread(self._journal.is_cleanup_fenced, request.vm_id):
            return failed(request, "fenced", "a retained disk from this VM has been reattached elsewhere")
        if await find_domain(self._client, request.libvirt_uuid) is not None:
            return failed(request, "refused", "the VM's domain still exists")

        names = volume_names(request.vm_id, spec.data_disk_count, seed=spec.has_seed)
        await self._remove_volumes(spec.storage_pool_uuid, names)
        await self._iso_media.remove_unused(request.vm_id, spec.storage_pool_uuid, None)
        if self._journal is not None:
            await asyncio.to_thread(self._journal.mark_cleaned, request.vm_id)
        return done(request, "cleaned")

    async def snapshot(self, request: CommandRequest) -> CommandResponse:
        """
        Delegate live and offline snapshots.

        :param request: requested snapshot operation.
        :return: The command outcome and any failure reason.
        """
        return await self._snapshot_handler.snapshot(request)

    async def backup(self, request: CommandRequest) -> CommandResponse:
        """
        Create, restore or delete a checksummed VM disk backup.

        :param request: a backup command.
        :return: The command outcome and any failure reason.
        """
        spec = request.backup
        if spec is None or self._backups is None:
            return failed(request, "refused", "backups are not enabled on this host")
        if any(disk.storage_pool_uuid not in self._pools for disk in spec.disks):
            return failed(request, "not-approved", "backup references an unapproved storage pool")

        if request.kind is CommandKind.BACKUP_DELETE:
            try:
                await asyncio.to_thread(self._backups.delete_backup, spec.backup_id)
            except BackupError as error:
                return failed(request, "backup-delete", str(error))
            return done(request, "backup-deleted")

        domain = await find_domain(self._client, request.libvirt_uuid)
        if domain is None:
            return failed(request, "missing", "the domain does not exist")
        if not (request.kind is CommandKind.BACKUP_CREATE and spec.quiesce):
            refusal = await require_stopped(self._client, request, domain)
            if refusal is not None:
                return refusal

        try:
            if request.kind is CommandKind.BACKUP_CREATE:
                return await self._create_backup(self._backups, request, spec, domain)

            await self._backups.restore_disks(
                self._client, spec.backup_id, spec.disks, verify_checksums=spec.verify_checksums
            )
        except BackupError as error:
            return failed(request, "backup-error", str(error))

        return done(request, "backup-restored", VmRuntimeState.STOPPED)

    async def move_disk(self, request: CommandRequest) -> CommandResponse:
        """
        Move an owned volume of a VM from its current pool to another approved pool (offline or live).

        :param request: a ``DISK_MOVE`` command.
        :return: The command outcome and any failure reason.
        """
        spec = request.disk_move
        if spec is None or spec.source_pool_uuid not in self._pools or spec.target_pool_uuid not in self._pools:
            return failed(request, "not-approved", "source or target storage pool is not approved")
        if not self._is_approved(spec.configure):
            return failed(request, "not-approved", "configure reference is not approved here")

        domain = await find_domain(self._client, request.libvirt_uuid)
        if domain is None:
            return failed(request, "missing", "the domain does not exist")

        state = RUNTIME_STATES.get(await self._client.get_domain_state(domain), VmRuntimeState.UNKNOWN)
        refusal = _disk_move_refusal(request, spec.live, state)
        if refusal is not None:
            return refusal

        resolved = await self._resolve_layout_resources(request, spec.configure)
        if isinstance(resolved, CommandResponse):
            return resolved

        if spec.live and state in (VmRuntimeState.RUNNING, VmRuntimeState.PAUSED):
            new_path = await self._live_copy_volume_to_pool(domain, spec)
        else:
            new_path = await self._copy_volume_to_pool(spec)

        resolved = replace(resolved, source_overrides={spec.volume_name: new_path})
        layout = self._layout(request, spec.configure, domain, resolved)
        if layout is None:
            return failed(request, "mismatch", "the domain is not exactly what the platform made")

        await self._client.define_domain(build_domain(layout))
        await self._remove_volumes(spec.source_pool_uuid, [spec.volume_name])
        is_running = state in (VmRuntimeState.RUNNING, VmRuntimeState.PAUSED)
        stage = "disk-live-moved" if spec.live and is_running else "disk-moved"
        return done(request, stage, state if spec.live else VmRuntimeState.STOPPED)

    async def export_ova(self, request: CommandRequest) -> CommandResponse:
        """
        Export a stopped VM's disks and OVF metadata into the agent OVA store.

        :param request: an ``OVA_EXPORT`` command.
        :return: The command outcome and any failure reason.
        """
        spec = request.ova_export
        if spec is None or self._ova is None:
            return failed(request, "refused", "OVA export is not enabled on this host")
        if any(disk.storage_pool_uuid not in self._pools for disk in spec.disks):
            return failed(request, "not-approved", "OVA export references an unapproved storage pool")

        domain = await find_domain(self._client, request.libvirt_uuid)
        if domain is None:
            return failed(request, "missing", "the domain does not exist")
        refusal = await require_stopped(self._client, request, domain)
        if refusal is not None:
            return refusal

        try:
            result = await self._ova.export_vm(self._client, request.vm_id, spec)
        except OvaError as error:
            return failed(request, "ova-error", str(error))

        return CommandResponse(
            command_id=request.command_id,
            outcome=CommandOutcome.SUCCEEDED,
            stage="ova-exported",
            observed_state=VmRuntimeState.STOPPED,
            ova_bytes=result.total_bytes,
            ova_sha256=result.sha256,
        )

    async def hot_plug_cpu_mem(self, request: CommandRequest) -> CommandResponse:
        """
        Dynamically change vCPUs or memory on a running VM.

        :param request: ``HOT_PLUG_CPU_MEM`` command.
        :return: The command outcome and any failure reason.
        """
        if not self._online_ops:
            return failed(request, "refused", "online operations are not enabled on this host")
        return await self._online.hot_plug_cpu_mem(request)

    async def hot_plug_device(self, request: CommandRequest) -> CommandResponse:
        """
        Attach or detach a disk or extra NIC via ``attach_domain_device`` / ``detach_domain_device``.

        :param request: ``HOT_PLUG_DEVICE`` command.
        :return: The command outcome and any failure reason.
        """
        if not self._online_ops:
            return failed(request, "refused", "online operations are not enabled on this host")
        return await self._online.hot_plug_device(request)

    async def resize_disk(self, request: CommandRequest) -> CommandResponse:
        """
        Grow an owned virtual disk online or offline.

        :param request: ``DISK_RESIZE`` command.
        :return: The command outcome and any failure reason.
        """
        if not self._online_ops:
            return failed(request, "refused", "online operations are not enabled on this host")
        return await self._online.resize_disk(request)

    async def clone_vm(self, request: CommandRequest) -> CommandResponse:
        """
        Clone a VM root volume (full copy or qcow2 linked clone) and define the cloned domain.

        :param request: ``VM_CLONE`` command.
        :return: The command outcome and any failure reason.
        """
        if not self._online_ops:
            return failed(request, "refused", "online operations are not enabled on this host")
        return await self._online.clone_vm(request)

    async def live_migrate(self, request: CommandRequest) -> CommandResponse:
        """
        Execute live VM migration to a peer host agent.

        :param request: ``LIVE_MIGRATE`` command.
        :return: The command outcome and any failure reason.
        """
        return await self._resilience.live_migrate(request)

    async def ft_configure(self, request: CommandRequest) -> CommandResponse:
        """
        Configure or fail over experimental QEMU COLO lockstep fault tolerance.

        :param request: ``FT_CONFIGURE`` command.
        :return: The command outcome and any failure reason.
        """
        return await self._resilience.ft_configure(request)

    async def _create_backup(
        self, store: BackupStore, request: CommandRequest, spec: BackupSpec, domain: Domain
    ) -> CommandResponse:
        """
        Export the VM disks and thaw filesystems when a quiesced backup finishes.

        :param store: configured backup store.
        :param request: accepted backup command.
        :param spec: validated backup options.
        :param domain: target libvirt guest.
        :return: The command outcome and any failure reason.
        """
        state = RUNTIME_STATES.get(await self._client.get_domain_state(domain), VmRuntimeState.STOPPED)
        froze = False
        if spec.quiesce and state is VmRuntimeState.RUNNING:
            await self._client.freeze_domain_filesystems(domain)
            froze = True
        try:
            exported = await store.export_disks(self._client, spec.backup_id, spec.disks)
        finally:
            if froze:
                await self._client.thaw_domain_filesystems(domain)
        return CommandResponse(
            command_id=request.command_id,
            outcome=CommandOutcome.SUCCEEDED,
            stage="backup-created",
            observed_state=state,
            backup_bytes=exported.total_bytes,
            backup_checksums=exported.checksums,
        )

    async def _undefine(self, request: CommandRequest, domain: Domain, allowed: set[str]) -> CommandResponse | None:
        """
        Undefine a stopped domain that references only allowed platform volumes.

        :param request: the command.
        :param domain: its domain.
        :param allowed: volume names owned by this VM or attached as retained disks.
        :return: a refusal, or ``None`` once the domain is gone.
        """
        refusal = await require_stopped(self._client, request, domain)
        if refusal is not None:
            return refusal
        if not source_names(domain) <= allowed:
            return failed(request, "foreign-disk", "the domain uses a disk the platform did not make")

        await self._client.undefine_domain(domain, flags=UNDEFINE_NVRAM | UNDEFINE_SNAPSHOTS_METADATA)
        return None

    async def _remove_volumes(self, pool: UUID, names: list[str]) -> None:
        """
        Delete each named volume that exists; absent ones are already done.

        :param pool: the pool.
        :param names: the volume names.
        """
        for name in reversed(names):
            try:
                await self._client.lookup_pool_volume(pool, name)
            except NoStorageVolumeError:
                continue
            await self._client.delete_pool_volume(pool, name)

    async def _remove_owned_volumes(self, default_pool: UUID, names: list[str], pool_map: dict[str, UUID]) -> None:
        """
        Delete each owned volume from its recorded pool (falling back to ``default_pool``).

        :param default_pool: default VM storage pool UUID.
        :param names: owned volume names.
        :param pool_map: optional per-volume pool override map.
        """
        for name in reversed(names):
            pool = pool_map.get(name, default_pool)
            try:
                await self._client.lookup_pool_volume(pool, name)
            except NoStorageVolumeError:
                continue
            await self._client.delete_pool_volume(pool, name)

    async def _copy_volume_to_pool(self, spec: DiskMoveSpec) -> str:
        """
        Copy a volume into the destination pool, replacing a stale target copy.

        :param spec: validated disk move request.
        """
        new_path = await self._client.get_pool_volume_path(spec.target_pool_uuid, spec.volume_name)
        try:
            await self._client.lookup_pool_volume(spec.source_pool_uuid, spec.volume_name)
        except NoStorageVolumeError:
            await self._client.lookup_pool_volume(spec.target_pool_uuid, spec.volume_name)
            return new_path

        await self._remove_volumes(spec.target_pool_uuid, [spec.volume_name])
        await self._client.create_pool_volume(
            spec.target_pool_uuid, _volume_model(spec.volume_name, spec.capacity_bytes, "qcow2")
        )
        reader = await self._client.download_pool_volume(spec.source_pool_uuid, spec.volume_name)
        writer = await self._client.upload_pool_volume(spec.target_pool_uuid, spec.volume_name, 0, 0)

        try:
            async for chunk in read_chunks(reader.read, COPY_CHUNK):
                await writer.write(chunk)
        finally:
            await reader.close()
            await writer.close()
        return await self._client.get_pool_volume_path(spec.target_pool_uuid, spec.volume_name)

    async def _live_copy_volume_to_pool(self, domain: Domain, spec: DiskMoveSpec) -> str:
        """
        Mirror a running disk to its destination using libvirt blockcopy and pivot.

        :param domain: running libvirt domain.
        :param spec: validated disk move request.
        """
        target_dev = "vda"
        for disk in domain.devices.disks if domain.devices else []:
            src_file = getattr(getattr(disk, "source", None), "file", None)
            if src_file and Path(src_file).name == spec.volume_name and disk.target is not None:
                target_dev = disk.target.dev
                break

        await self._remove_volumes(spec.target_pool_uuid, [spec.volume_name])
        await self._client.create_pool_volume(
            spec.target_pool_uuid, _volume_model(spec.volume_name, spec.capacity_bytes, "qcow2")
        )
        new_path = await self._client.get_pool_volume_path(spec.target_pool_uuid, spec.volume_name)

        raw_xml = build_disk_device(new_path, target_dev, "qcow2", spec.configure.hardware).to_xml()
        dest_xml = raw_xml.decode() if isinstance(raw_xml, bytes) else raw_xml
        try:
            # Flags: 2 = VIR_DOMAIN_BLOCK_COPY_REUSE_EXTERNAL, then pivot via ABORT_PIVOT (flags=2).
            await self._client.copy_domain_block(domain, target_dev, dest_xml, flags=2)
            with contextlib.suppress(NotSupportedError, OperationInvalidError):
                await self._client.abort_domain_block_job(domain, target_dev, flags=2)
            return new_path
        except NotSupportedError:
            await self._remove_volumes(spec.target_pool_uuid, [spec.volume_name])
            return await self._copy_volume_to_pool(spec)

    def _is_approved(self, spec: ConfigureSpec) -> bool:
        """
        Check that all referenced storage pools and extra NIC networks are approved.

        :param spec: configuration spec.
        """
        if spec.storage_pool_uuid not in self._pools:
            return False
        if any(pool_uuid not in self._pools for pool_uuid in spec.owned_disk_pools.values()):
            return False
        if any(disk.pool_uuid not in self._pools for disk in spec.attached_disks):
            return False
        return self._networks is None or all(nic.network_uuid in self._networks for nic in spec.extra_nics)

    async def _configure_stopped(self, request: CommandRequest, spec: ConfigureSpec) -> CommandResponse:
        """
        Validate the stopped domain, then reserve and apply its configuration.

        :param request: Configure command.
        :param spec: Target configuration.
        :return: Completion or a refusal with its reason.
        """
        if not self._is_approved(spec):
            return failed(request, "not-approved", "the pool or network is not approved here")
        if (hw_error := validate_layout_hardware(spec.vcpus, spec.memory_mib, spec.hardware)) is not None:
            return failed(request, "invalid-hardware", hw_error)

        domain = await find_domain(self._client, request.libvirt_uuid)
        if domain is None:
            return failed(request, "missing", "the domain does not exist")
        refusal = await require_stopped(self._client, request, domain)
        if refusal is not None:
            return refusal

        reservation_error = await self._reserve_configure_disks(request, spec)
        if reservation_error is not None:
            return reservation_error

        prepared = await self._prepare_configure_layout(request, spec, domain)
        if isinstance(prepared, CommandResponse):
            if self._journal is not None and spec.attached_disks:
                await asyncio.to_thread(self._journal.release_reserved_disks, request.vm_id)

            return prepared

        layout, iso_path = prepared
        await self._client.define_domain(build_domain(layout))
        if spec.iso is not None or _existing_cdrom_iso_path(domain) is not None:
            await self._iso_media.remove_unused(request.vm_id, spec.storage_pool_uuid, iso_path)
        if self._journal is not None:
            await asyncio.to_thread(self._journal.confirm_attached_disks, request.vm_id, spec.attached_disks)
        return done(request, "configured", VmRuntimeState.STOPPED)

    async def _reserve_configure_disks(self, request: CommandRequest, spec: ConfigureSpec) -> CommandResponse | None:
        """
        Reserve retained-disk ownership before resolving the stopped domain layout.

        :param request: Configure command.
        :param spec: Target configuration.
        :return: A refusal if reservation failed, or None when reserved or unnecessary.
        """
        if spec.attached_disks:
            if self._journal is None:
                return failed(request, "refused", "disk ownership journal is unavailable")
            ledger_refusal = await asyncio.to_thread(
                self._journal.reserve_attached_disks, request.vm_id, request.command_id, spec.attached_disks
            )
            if ledger_refusal is not None:
                return failed(request, "fenced", ledger_refusal)

        return None

    async def _prepare_configure_layout(
        self, request: CommandRequest, spec: ConfigureSpec, domain: Domain
    ) -> tuple[Layout, str | None] | CommandResponse:
        """
        Resolve the disk, NIC and ISO configuration before defining the domain.

        :param request: Configure command.
        :param spec: Target configuration.
        :param domain: Existing domain definition.
        :return: Replacement layout and prepared ISO path, or a refusal.
        """
        resolved = await self._resolve_layout_resources(request, spec)
        if isinstance(resolved, CommandResponse):
            return resolved

        iso_path = await self._iso_media.prepare(request, spec, domain)
        if isinstance(iso_path, CommandResponse):
            return iso_path

        resolved = replace(resolved, iso_path=iso_path)
        layout = self._layout(request, spec, domain, resolved)
        if layout is None:
            return failed(request, "mismatch", "the domain is not exactly what the platform made")

        return layout, iso_path

    async def _resolve_layout_resources(
        self, request: CommandRequest, spec: ConfigureSpec
    ) -> ResolvedLayout | CommandResponse:
        """
        Resolve the retained disks and extra NICs before changing the domain.

        :param request: Command receiving a refusal if a resource is missing.
        :param spec: Configuration identifying the attachments.
        :return: Resolved host paths and network names, or a failure response.
        """
        paths = await attached_volume_paths(self._client, request, spec.attached_disks)
        if isinstance(paths, CommandResponse):
            return paths

        interfaces = await self._extra_interfaces(request, spec)
        if isinstance(interfaces, CommandResponse):
            return interfaces

        return ResolvedLayout(paths, interfaces)

    async def _extra_interfaces(
        self, request: CommandRequest, spec: ConfigureSpec
    ) -> list[ExtraInterface] | CommandResponse:
        """
        Resolve libvirt network names for extra NICs.

        :param request: configure command.
        :param spec: configure spec.
        :return: Libvirt network names for extra NICs.
        """
        interfaces: list[ExtraInterface] = []
        for nic in sorted(spec.extra_nics, key=lambda n: n.slot):
            try:
                network = await self._client.lookup_network(nic.network_uuid)
            except NoNetworkError as error:
                return failed(request, "missing", str(error))
            interfaces.append(ExtraInterface.from_spec(network.name or "", nic))
        return interfaces

    @staticmethod
    def _layout(
        request: CommandRequest, spec: ConfigureSpec, domain: Domain, resolved: ResolvedLayout
    ) -> Layout | None:
        """
        Describe the target definition if the domain is owned by the platform.

        :param request: configure command.
        :param spec: target configuration.
        :param domain: existing libvirt domain.
        :param resolved: resolved host paths and additional interfaces.
        :return: The target definition if the domain is owned by the platform.
        """
        names = volume_names(request.vm_id, spec.data_disk_count, seed=spec.has_seed)
        sources = {Path(path).name: path for path in source_paths(domain)}
        if resolved.source_overrides:
            sources.update(resolved.source_overrides)
        interfaces = domain.devices.interfaces if domain.devices else []

        iso_name = f"virtbyte-{request.vm_id}-iso.iso"
        extra_names = set(sources) - set(names) - {iso_name}
        if not set(names) <= set(sources) or len(interfaces) < 1:
            return None

        own_prefix = f"virtbyte-{request.vm_id}-"
        if any(name.startswith(own_prefix) or not _PLATFORM_VOLUME_RE.match(name) for name in extra_names):
            return None

        interface = interfaces[0]
        network = getattr(getattr(interface, "source", None), "network", None)
        mac = interface.mac.address if interface.mac else None
        if network is None or mac is None:
            return None

        effective_iso = (
            resolved.iso_path if resolved.iso_path is not None or spec.iso is None else _existing_cdrom_iso_path(domain)
        )
        paths = Paths(
            root=sources[names[0]],
            data=[sources[name] for name in names[1:] if "-data" in name],
            seed=sources.get(f"virtbyte-{request.vm_id}-seed.iso"),
            iso=effective_iso,
            attached=resolved.attached_paths,
        )
        return Layout(
            name=domain.name,
            uuid=request.libvirt_uuid,
            vcpus=spec.vcpus,
            memory_mib=spec.memory_mib,
            hardware=spec.hardware,
            paths=paths,
            network=network,
            mac=mac,
            kvm=domain.type == "kvm",
            extra_interfaces=resolved.extra_interfaces,
        )


def _existing_cdrom_iso_path(domain: Domain) -> str | None:
    """
    Return the attached CD-ROM ISO path on ``ISO_TARGET`` if one exists.

    :param domain: existing libvirt domain model.
    :return: The attached CD-ROM ISO path on ``ISO_TARGET`` if one exists.
    """
    disks = domain.devices.disks if domain.devices else []
    for disk in disks:
        is_cdrom = disk.device == "cdrom" and disk.target is not None and disk.target.dev == ISO_TARGET
        if is_cdrom and (source := getattr(disk, "source", None)) is not None and getattr(source, "file", None):
            return str(source.file)
    return None


def _volume_model(name: str, capacity_bytes: int, image_format: str) -> Volume:
    """
    Build a typed libvirtpy ``Volume`` definition.

    :param name: volume filename.
    :param capacity_bytes: virtual capacity in bytes.
    :param image_format: volume format string (``qcow2`` or ``raw``).
    :return: A typed libvirtpy ``Volume`` definition.
    """
    return Volume(
        type="file",
        name=name,
        capacity=Capacity(value=capacity_bytes, unit="bytes"),
        target=VolumeTarget(format=VolumeFormat(type=image_format)),
    )


def _disk_move_refusal(request: CommandRequest, live: bool, state: VmRuntimeState) -> CommandResponse | None:
    """
    Check whether the runtime state permits the requested disk move mode.

    :param request: Disk move command.
    :param live: Whether an online move was requested.
    :param state: Observed VM runtime state.
    :return: Refusal for an incompatible state, or None when permitted.
    """
    if not live and state is not VmRuntimeState.STOPPED:
        return failed(request, "not-stopped", f"the guest is {state.value}")

    if live and state not in (VmRuntimeState.RUNNING, VmRuntimeState.PAUSED, VmRuntimeState.STOPPED):
        return failed(request, "invalid-state", f"live disk move invalid while VM is {state.value}")

    return None
