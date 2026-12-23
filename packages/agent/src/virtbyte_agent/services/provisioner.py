"""
Create one stopped VM: a volume, optionally filled from a cached image, and a domain.

Everything libvirt is built from typed libvirtpy models; no XML is concatenated. The
command journal already recorded the command before this runs, and every step first
looks at what exists, so a replay after a crash resumes instead of duplicating. A
domain that already exists is accepted only if it matches the request exactly; an
existing domain or volume is never deleted or overwritten.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.rpc.errors import NoDomainError, NoNetworkError, NoStoragePoolError, NoStorageVolumeError
from libvirtpy.xml._shared.storage import Capacity
from libvirtpy.xml.domain import Domain
from libvirtpy.xml.storage import Volume
from libvirtpy.xml.storage.volume import VolumeBackingStore, VolumeFormat, VolumeTarget

from virtbyte_agent.collectors.hypervisor import RUNTIME_STATES, kvm_supported
from virtbyte_agent.domain.hardware import (
    ExtraInterface,
    Layout,
    Paths,
    build_domain,
    disk_targets,
    domain_targets,
    validate_layout_hardware,
)
from virtbyte_agent.integrations.image_cache import ImageCache
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.guest_storage import attached_volume_paths, pool_has_volume
from virtbyte_agent.services.responses import done, failed, retryable
from virtbyte_contracts.commands import (
    MAX_SEED_BYTES,
    CloudInitSpec,
    CommandOutcome,
    CommandRequest,
    CommandResponse,
    ExtraNicSpec,
    ImageSource,
    ProvisionSpec,
)
from virtbyte_contracts.observation import VmRuntimeState
from virtbyte_contracts.storage import IsoSource

__all__ = ["Provisioner", "ProvisioningArtifacts", "ProvisioningPolicy", "SeedBuilder"]

GIB: Final[int] = 1 << 30
UPLOAD_BLOCK: Final[int] = 1 << 20

type SeedBuilder = Callable[[UUID, CloudInitSpec], Awaitable[bytes]]


SUPPORTED_POOL_TYPES: Final[frozenset[str]] = frozenset({"dir", "netfs", "iscsi", "logical"})


@dataclass(frozen=True, slots=True)
class ProvisioningPolicy:
    """
    Host-approved storage pools, networks and virtualization requirements.
    """

    pools: frozenset[UUID]
    networks: frozenset[UUID]
    require_kvm: bool = True


@dataclass(frozen=True, slots=True)
class ProvisioningArtifacts:
    """
    Verified image cache and optional cloud-init seed builder.
    """

    cache: ImageCache
    seed_builder: SeedBuilder | None = None


class Provisioner:
    """
    Provisions stopped VMs on the pools and networks the operator approved.
    """

    def __init__(
        self,
        client: AsyncLibvirtClient,
        policy: ProvisioningPolicy,
        artifacts: ProvisioningArtifacts,
        *,
        journal: CommandJournal | None = None,
    ) -> None:
        """
        Create the provisioner.

        :param client: the libvirt connection, with write access.
        :param policy: operator-approved pools and networks, and KVM requirement.
        :param artifacts: verified root-image cache and optional seed builder.
        :param journal: shared command/disk ledger for retained disk attachment.
        """
        self._client = client
        self.cache = artifacts.cache
        self._pools = policy.pools
        self._networks = policy.networks

        self._require_kvm = policy.require_kvm
        self.seed_builder = artifacts.seed_builder
        self._journal = journal

    def bind_journal(self, journal: CommandJournal) -> None:
        """
        Attach the command journal when constructed outside the agent lifespan.

        :param journal: the shared command journal.
        """
        if self._journal is None:
            self._journal = journal

    async def provision(self, request: CommandRequest) -> CommandResponse:
        """
        Create the VM, or confirm that an earlier attempt already did.

        :param request: a PROVISION command with its spec.
        :return: The command outcome and any failure reason.
        """
        spec = request.provision
        if spec is None:
            return failed(request, "refused", "no spec")
        if (error := self._approval_error(spec)) is not None:
            return failed(request, "not-approved", error or None)
        if (hw_error := validate_layout_hardware(spec.vcpus, spec.memory_mib, spec.hardware)) is not None:
            return failed(request, "invalid-hardware", hw_error or None)

        existing = await self._existing_domain(request.libvirt_uuid)
        if existing is not None:
            return await self._confirm(request, spec, existing)

        refusal = await self._require_ready(request, spec)
        if refusal is not None:
            return refusal
        return await self._provision_new(request, spec)

    async def _provision_new(self, request: CommandRequest, spec: ProvisionSpec) -> CommandResponse:
        """
        Reserve retained disks, prepare volumes and define the new domain.

        :param request: Admitted provision command.
        :param spec: Requested domain and storage layout.
        :return: Definition outcome or a refusal from volume preparation.
        """
        if spec.attached_disks:
            if self._journal is None:
                return failed(request, "refused", "disk ownership journal is unavailable")
            ledger_refusal = await asyncio.to_thread(
                self._journal.reserve_attached_disks, request.vm_id, request.command_id, spec.attached_disks
            )
            if ledger_refusal is not None:
                return failed(request, "fenced", ledger_refusal or None)

        paths = await self._volumes(request, spec)
        if isinstance(paths, CommandResponse):
            if paths.outcome is CommandOutcome.FAILED and self._journal is not None and spec.attached_disks:
                await asyncio.to_thread(self._journal.release_reserved_disks, request.vm_id)
            return paths

        layout = await self._build_layout(request, spec, paths)
        domain = await self._client.define_domain(build_domain(layout))
        if self._journal is not None and spec.attached_disks:
            await asyncio.to_thread(self._journal.confirm_attached_disks, request.vm_id, spec.attached_disks)
        state = await self._client.get_domain_state(domain)
        return done(request, "defined", state=RUNTIME_STATES.get(state, VmRuntimeState.UNKNOWN))

    def _approval_error(self, spec: ProvisionSpec) -> str | None:
        """
        Check that every requested storage pool and network is approved on this host.

        :param spec: provision spec.
        """
        if spec.storage_pool_uuid not in self._pools or spec.network_uuid not in self._networks:
            return "the pool or network is not approved on this host"
        if any(disk.pool_uuid not in self._pools for disk in spec.attached_disks):
            return "an attached disk's pool is not approved on this host"
        if any(nic.network_uuid not in self._networks for nic in spec.extra_nics):
            return "an extra NIC's network is not approved on this host"
        return None

    async def _build_layout(self, request: CommandRequest, spec: ProvisionSpec, paths: Paths) -> Layout:
        """
        Resolve libvirt network names and build the immutable domain layout.

        :param request: the provision command.
        :param spec: its spec.
        :param paths: resolved host volume paths.
        :return: Libvirt network names and build the immutable domain layout.
        """
        network = await self._client.lookup_network(spec.network_uuid)
        extras = [await self._extra_interface(nic) for nic in sorted(spec.extra_nics, key=lambda n: n.slot)]

        return Layout(
            name=spec.name,
            uuid=request.libvirt_uuid,
            vcpus=spec.vcpus,
            memory_mib=spec.memory_mib,
            hardware=spec.hardware,
            paths=paths,
            network=network.name or "",
            mac=spec.mac,
            kvm=await kvm_supported(self._client),
            extra_interfaces=extras,
        )

    async def _extra_interface(self, nic: ExtraNicSpec) -> ExtraInterface:
        """
        Resolve one additional NIC's approved libvirt network name.

        :param nic: extra NIC descriptor.
        :return: One additional NIC's approved libvirt network name.
        """
        network = await self._client.lookup_network(nic.network_uuid)
        return ExtraInterface.from_spec(network.name or "", nic)

    async def _existing_domain(self, libvirt_uuid: UUID) -> Domain | None:
        """
        Look up the domain the VM will have, if an earlier attempt defined it.

        :param libvirt_uuid: the guest's UUID, assigned by the backend.
        """
        try:
            return await self._client.lookup_domain(libvirt_uuid)
        except NoDomainError:
            return None

    async def _confirm(self, request: CommandRequest, spec: ProvisionSpec, domain: Domain) -> CommandResponse:
        """
        Accept an existing domain only if it is exactly what was asked for.

        :param request: the command.
        :param spec: its spec.
        :param domain: the domain libvirt already has under this UUID.
        :return: The command outcome and any failure reason.
        """
        memory_kib = (domain.memory.value if domain.memory else 0) * _unit_factor(domain)
        expected_macs = [spec.mac, *(nic.mac for nic in spec.extra_nics)]
        matches = (
            domain.name == spec.name
            and domain.vcpu is not None
            and domain.vcpu.value == spec.vcpus
            and memory_kib == spec.memory_mib * 1024
            and all(_has_mac(domain, mac) for mac in expected_macs)
            and domain_targets(domain) == _expected(spec)
        )
        if not matches:
            return failed(request, "mismatch", "a domain with this UUID exists with a different configuration")

        if self._journal is not None and spec.attached_disks:
            await asyncio.to_thread(self._journal.confirm_attached_disks, request.vm_id, spec.attached_disks)
        state = RUNTIME_STATES.get(await self._client.get_domain_state(domain), VmRuntimeState.UNKNOWN)
        return done(request, "already-defined", state=state)

    async def _require_ready(self, request: CommandRequest, spec: ProvisionSpec) -> CommandResponse | None:
        """
        Check that every approved pool and network exists, works, and KVM is available.

        :param request: the command.
        :param spec: its spec.
        :return: a refusal, or ``None`` if the host can proceed.
        """
        pool_ids = {spec.storage_pool_uuid, *(d.pool_uuid for d in spec.attached_disks)}
        network_ids = {spec.network_uuid, *(n.network_uuid for n in spec.extra_nics)}
        try:
            for pool_id in pool_ids:
                pool = await self._client.lookup_pool(pool_id)
                if str(getattr(pool.type, "value", pool.type)) not in SUPPORTED_POOL_TYPES:
                    return failed(request, "refused", "unsupported storage pool type")
                if not await self._client.is_pool_active(pool):
                    return failed(request, "inactive", "the pool is not active")
            for network_id in network_ids:
                network = await self._client.lookup_network(network_id)
                if not await self._client.is_network_active(network):
                    return failed(request, "inactive", "the network is not active")
        except (NoStoragePoolError, NoNetworkError, NoDomainError) as error:
            return failed(request, "missing", str(error) or None)
        if self._require_kvm and not await kvm_supported(self._client):
            return failed(request, "no-kvm", "the host does not offer KVM")
        return None

    async def _volumes(self, request: CommandRequest, spec: ProvisionSpec) -> Paths | CommandResponse:
        """
        Create the root, data and seed volumes and resolve attached retained volumes.

        :param request: the command.
        :param spec: its spec.
        :return: their paths, or a response that ends the command.
        """
        if spec.cloud_init is not None and self.seed_builder is None:
            return failed(request, "no-cloud-init", "this agent cannot build cloud-init media")

        root = await self._root_volume(request, spec)
        if isinstance(root, CommandResponse):
            return root

        attached = await attached_volume_paths(self._client, request, spec.attached_disks)
        if isinstance(attached, CommandResponse):
            return attached

        data = [
            await self._blank_volume(request, spec, number, disk.size_gib)
            for number, disk in enumerate(spec.data_disks, start=1)
        ]
        seed = await self._seed_volume(request, spec)
        iso = await self._iso_volume(request, spec)
        if isinstance(iso, CommandResponse):
            return iso
        return Paths(root=root, data=data, seed=seed, iso=iso, attached=attached)

    async def _blank_volume(self, request: CommandRequest, spec: ProvisionSpec, number: int, size_gib: int) -> str:
        """
        Create one blank data volume, or reuse an earlier attempt's empty one.

        :param request: the command.
        :param spec: its spec.
        :param number: the disk's number, from 1.
        :param size_gib: its size.
        """
        name = f"virtbyte-{request.vm_id}-data{number}.qcow2"
        pool = spec.storage_pool_uuid
        try:
            await self._client.lookup_pool_volume(pool, name)
        except NoStorageVolumeError:
            await self._client.create_pool_volume(pool, _volume_model(name, size_gib * GIB, "qcow2"))
        return await self._client.get_pool_volume_path(pool, name)

    async def _seed_volume(self, request: CommandRequest, spec: ProvisionSpec) -> str | None:
        """
        Build the seed media and upload it into a fresh volume.

        Seed media is rebuilt from the same typed settings and replaces any partial
        earlier copy; no domain exists yet, so nothing can be using it.

        :param request: the command.
        :param spec: its spec.
        :return: the volume's path, or ``None`` without cloud-init.
        """
        if spec.cloud_init is None or self.seed_builder is None:
            return None

        name = f"virtbyte-{request.vm_id}-seed.iso"
        pool = spec.storage_pool_uuid
        media = await self.seed_builder(request.vm_id, spec.cloud_init)
        try:
            await self._client.lookup_pool_volume(pool, name)
            await self._client.delete_pool_volume(pool, name)
        except NoStorageVolumeError:
            pass

        await self._client.create_pool_volume(pool, _volume_model(name, MAX_SEED_BYTES, "raw"))
        stream = await self._client.upload_pool_volume(pool, name, 0, len(media))
        await stream.write(media)
        await stream.close()
        return await self._client.get_pool_volume_path(pool, name)

    async def _root_volume(self, request: CommandRequest, spec: ProvisionSpec) -> str | CommandResponse:
        """
        Create (or reuse an earlier attempt's) root volume and fill it.

        :param request: the command.
        :param spec: its spec.
        :return: the volume's path, or a response that ends the command.
        """
        name = f"virtbyte-{request.vm_id}-root.qcow2"
        pool = spec.storage_pool_uuid
        try:
            volume = await self._client.lookup_pool_volume(pool, name)
            reused = True
        except NoStorageVolumeError:
            volume = None
            reused = False

        image_target = await self._local_pool_target(spec.image)
        if image_target is not None and spec.image is not None:
            return await self._clone_root_volume(name, spec, image_target, reused)

        if spec.image is not None and self.cache.verified_size(spec.image.sha256) != spec.image.file_bytes:
            return retryable(request, "image-missing", "the image is not in the agent cache")

        # A partial earlier copy is never trusted: with no domain yet, start over.
        if reused and spec.image is not None:
            await self._client.delete_pool_volume(pool, name)
            volume = None
        if volume is None:
            volume = await self._client.create_pool_volume(pool, _volume_model(name, _root_capacity(spec), "qcow2"))
        if spec.image is not None:
            await self._fill(spec, spec.image, name, self.cache.path(spec.image.sha256))
        return await self._client.get_pool_volume_path(pool, name)

    async def _clone_root_volume(
        self, name: str, spec: ProvisionSpec, image_target: tuple[UUID, str], reused: bool
    ) -> str:
        """
        Clone a verified local image into the destination root volume.

        :param name: Target volume name.
        :param spec: Provisioning and clone options.
        :param image_target: Source pool UUID and image volume name.
        :param reused: Whether a previous root volume needs replacement.
        :return: Host path of the cloned root volume.
        """
        src_pool_uuid, src_volume_name = image_target
        pool = spec.storage_pool_uuid
        if reused:
            await self._client.delete_pool_volume(pool, name)

        if spec.linked_clone:
            linked_path = await self._try_create_linked_clone(name, spec, src_pool_uuid, src_volume_name)
            if linked_path is not None:
                return linked_path

        clone_model = _volume_model(name, _root_capacity(spec), "qcow2")
        await self._client.create_pool_volume_from(pool, clone_model, src_volume_name, source_pool=src_pool_uuid)
        if spec.image is not None and spec.disk_gib * GIB > spec.image.virtual_bytes:
            await self._client.resize_pool_volume(pool, name, spec.disk_gib * GIB)

        return await self._client.get_pool_volume_path(pool, name)

    async def _iso_volume(self, request: CommandRequest, spec: ProvisionSpec) -> str | CommandResponse | None:
        """
        Resolve or copy a verified ISO image into a read-only CD-ROM volume when requested.

        :param request: the command.
        :param spec: its spec.
        :return: the ISO volume path, ``None``, or a retryable response if uncached.
        """
        if spec.iso is None:
            return None

        iso_target = await self._local_pool_target(spec.iso)
        if iso_target is not None:
            src_pool_uuid, src_volume_name = iso_target
            return await self._client.get_pool_volume_path(src_pool_uuid, src_volume_name)

        if self.cache.verified_size(spec.iso.sha256) != spec.iso.file_bytes:
            return retryable(request, "iso-missing", "the ISO is not in the agent cache")

        name = f"virtbyte-{request.vm_id}-iso.iso"
        pool = spec.storage_pool_uuid
        try:
            await self._client.lookup_pool_volume(pool, name)
            await self._client.delete_pool_volume(pool, name)
        except NoStorageVolumeError:
            pass

        await self._client.create_pool_volume(pool, _volume_model(name, spec.iso.file_bytes, "raw"))
        await self._upload_file(pool, name, self.cache.path(spec.iso.sha256), spec.iso.file_bytes)
        return await self._client.get_pool_volume_path(pool, name)

    async def _local_pool_target(self, source: ImageSource | IsoSource | None) -> tuple[UUID, str] | None:
        """
        Return ``(pool_uuid, volume_name)`` if ``source`` resides in an active pool on this host.

        :param source: optional image or ISO descriptor.
        :return: ``(pool_uuid, volume_name)`` if ``source`` resides in an active pool on this host.
        """
        if source is None or source.pool_uuid is None or source.volume_name is None:
            return None
        if not await pool_has_volume(self._client, source.pool_uuid, source.volume_name):
            return None
        return source.pool_uuid, source.volume_name

    async def _try_create_linked_clone(
        self,
        volume_name: str,
        spec: ProvisionSpec,
        src_pool_uuid: UUID,
        src_volume_name: str,
    ) -> str | None:
        """
        Create a CoW qcow2 overlay backed by ``src_volume_name`` when pool and format support backing chains.

        :param volume_name: new overlay volume filename.
        :param spec: VM provisioning spec.
        :param src_pool_uuid: source image pool UUID.
        :param src_volume_name: backing image volume filename.
        :return: created overlay volume path, or ``None`` if full cloning is required.
        """
        dest_pool = await self._client.lookup_pool(spec.storage_pool_uuid)
        pool_type = str(getattr(dest_pool.type, "value", dest_pool.type))
        if pool_type not in {"dir", "netfs"}:
            return None

        src_vol = await self._client.lookup_pool_volume(src_pool_uuid, src_volume_name)
        fmt_obj = src_vol.target.format if src_vol.target is not None else None
        raw_fmt = getattr(fmt_obj, "type", None)
        src_fmt = str(getattr(raw_fmt, "value", raw_fmt or ""))
        if src_fmt != "qcow2":
            return None

        backing_path = await self._client.get_pool_volume_path(src_pool_uuid, src_volume_name)
        if not backing_path:
            return None

        capacity = max(spec.disk_gib * GIB, spec.image.virtual_bytes if spec.image else 0)
        overlay = _volume_model(
            volume_name,
            capacity,
            "qcow2",
            backing_path=backing_path,
        )
        await self._client.create_pool_volume(spec.storage_pool_uuid, overlay)
        return await self._client.get_pool_volume_path(spec.storage_pool_uuid, volume_name)

    async def _fill(self, spec: ProvisionSpec, image: ImageSource, name: str, source: Path) -> None:
        """
        Stream the cached image into the volume and grow it to the disk size.

        :param spec: the spec.
        :param image: the spec's image.
        :param name: the volume.
        :param source: the cached artifact.
        """
        await self._upload_file(spec.storage_pool_uuid, name, source, image.file_bytes)
        if spec.disk_gib * GIB > image.virtual_bytes:
            await self._client.resize_pool_volume(spec.storage_pool_uuid, name, spec.disk_gib * GIB)

    async def _upload_file(self, pool: UUID, name: str, source: Path, file_bytes: int) -> None:
        """
        Stream local file bytes into an existing pool volume.

        :param pool: storage pool UUID.
        :param name: target volume name.
        :param source: source file path.
        :param file_bytes: declared byte count.
        """
        stream = await self._client.upload_pool_volume(pool, name, 0, file_bytes)
        with source.open("rb") as handle:
            for block in iter(lambda: handle.read(UPLOAD_BLOCK), b""):
                await stream.write(block)
        await stream.close()


def _root_capacity(spec: ProvisionSpec) -> int:
    """
    Return the capacity the root volume is created with.

    :param spec: the spec: the image's virtual size, or the whole blank disk.
    :return: The capacity the root volume is created with.
    """
    return spec.image.virtual_bytes if spec.image else spec.disk_gib * GIB


def _volume_model(
    name: str,
    capacity: int,
    image_format: str,
    *,
    backing_path: str | None = None,
) -> Volume:
    """
    Build a volume model, optionally backed by an existing qcow2 image file.

    :param name: the volume name.
    :param capacity: its size in bytes.
    :param image_format: ``qcow2`` or ``raw``.
    :param backing_path: optional host path to a read-only CoW backing file.
    :return: A volume model, optionally backed by an existing qcow2 image file.
    """
    backing = None
    if backing_path is not None:
        backing = VolumeBackingStore(path=backing_path, format=VolumeFormat(type="qcow2"))

    return Volume(
        name=name,
        capacity=Capacity(value=capacity, unit="bytes"),
        target=VolumeTarget(format=VolumeFormat(type=image_format)),
        backing_store=backing,
    )


def _expected(spec: ProvisionSpec) -> set[str]:
    """
    Return the disk device names a VM of this spec must have.

    :param spec: the spec.
    :return: The disk device names a VM of this spec must have.
    """
    return disk_targets(
        spec.hardware,
        len(spec.data_disks) + len(spec.attached_disks),
        seed=spec.cloud_init is not None,
        iso=spec.iso is not None,
    )


def _unit_factor(domain: Domain) -> int:
    """
    Return how many KiB one unit of the domain's memory is.

    :param domain: the domain.
    :return: How many KiB one unit of the domain's memory is.
    """
    unit = (domain.memory.unit if domain.memory else None) or "KiB"
    return {"KiB": 1, "MiB": 1024, "GiB": 1024 * 1024}.get(str(unit), 1)


def _has_mac(domain: Domain, mac: str) -> bool:
    """
    Tell whether the domain has a NIC with this address.

    :param domain: the domain.
    :param mac: the expected address.
    """
    devices = domain.devices
    interfaces = devices.interfaces if devices else []
    return any(i.mac is not None and i.mac.address == mac for i in interfaces)
