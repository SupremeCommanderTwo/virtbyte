"""
Agent online operations (Slice 19): hot-plug CPU/memory, hot-plug/detach disk/NIC, disk resize and VM clone.
"""

from typing import Final
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.rpc.errors import NoDomainError, NoStorageVolumeError
from libvirtpy.xml._shared.storage import Capacity
from libvirtpy.xml.domain import Domain
from libvirtpy.xml.storage import Volume
from libvirtpy.xml.storage.volume import VolumeBackingStore, VolumeFormat, VolumeTarget

from virtbyte_agent.collectors.hypervisor import RUNTIME_STATES, kvm_supported
from virtbyte_agent.domain.hardware import (
    ExtraInterface,
    Layout,
    Paths,
    build_disk_device,
    build_domain,
    build_interface_device,
)
from virtbyte_agent.integrations.streaming import read_chunks
from virtbyte_agent.services.responses import done, failed
from virtbyte_contracts.commands import (
    CommandRequest,
    CommandResponse,
    HotPlugDeviceSpec,
    VmCloneSpec,
)
from virtbyte_contracts.observation import VmRuntimeState

__all__ = ["OnlineOpsHandler"]

GIB: Final[int] = 1 << 30
COPY_CHUNK: Final[int] = 1 << 20


class OnlineOpsHandler:
    """
    Executes online VM operations and cloning against libvirt using typed models only.
    """

    def __init__(self, client: AsyncLibvirtClient, pools: frozenset[UUID], networks: frozenset[UUID] | None) -> None:
        """
        Initialise the online operations handler.

        :param client: writable libvirt client.
        :param pools: approved storage pool UUIDs.
        :param networks: optional approved network UUIDs.
        """
        self._client = client
        self._pools = pools
        self._networks = networks

    async def hot_plug_cpu_mem(self, request: CommandRequest) -> CommandResponse:
        """
        Dynamically adjust vCPUs and/or guest memory on a running VM.

        :param request: ``HOT_PLUG_CPU_MEM`` command.
        :return: The command outcome and any failure reason.
        """
        spec = request.hot_plug_cpu_mem
        if spec is None:
            return failed(request, "refused", "missing hot_plug_cpu_mem spec")

        domain = await self._lookup(request.libvirt_uuid)
        if domain is None:
            return failed(request, "missing", "the domain does not exist")

        state = RUNTIME_STATES.get(await self._client.get_domain_state(domain), VmRuntimeState.UNKNOWN)
        if state is not VmRuntimeState.RUNNING:
            return failed(request, "not-running", f"hot-plug requires running VM (observed {state.value})")

        if spec.vcpus is not None:
            await self._client.set_domain_vcpus(domain, spec.vcpus)
        if spec.memory_mib is not None:
            await self._client.set_domain_memory(domain, spec.memory_mib * 1024)
        return done(request, "hot-plugged-cpu-mem", state)

    async def hot_plug_device(self, request: CommandRequest) -> CommandResponse:
        """
        Attach or detach a data disk volume or extra NIC device via ``attach_domain_device`` / ``detach_domain_device``.

        :param request: ``HOT_PLUG_DEVICE`` command.
        :return: The command outcome and any failure reason.
        """
        spec = request.hot_plug_device
        if spec is None:
            return failed(request, "refused", "missing hot_plug_device spec")

        domain = await self._lookup(request.libvirt_uuid)
        if domain is None:
            return failed(request, "missing", "the domain does not exist")

        if spec.action in ("attach_disk", "detach_disk"):
            result = await self._handle_disk_device(request, domain, spec)
        else:
            result = await self._handle_nic_device(request, domain, spec)
        if result is not None:
            return result

        state = RUNTIME_STATES.get(await self._client.get_domain_state(domain), VmRuntimeState.UNKNOWN)
        return done(request, f"hot-{spec.action}", state)

    async def resize_disk(self, request: CommandRequest) -> CommandResponse:
        """
        Grow an owned disk volume online via ``resize_domain_block`` or offline via ``resize_pool_volume``.

        :param request: ``DISK_RESIZE`` command.
        :return: The command outcome and any failure reason.
        """
        spec = request.disk_resize
        if spec is None or spec.storage_pool_uuid not in self._pools:
            return failed(request, "not-approved", "storage pool is not approved")

        domain = await self._lookup(request.libvirt_uuid)
        if domain is None:
            return failed(request, "missing", "the domain does not exist")

        state = RUNTIME_STATES.get(await self._client.get_domain_state(domain), VmRuntimeState.UNKNOWN)
        if state is VmRuntimeState.RUNNING:
            await self._client.resize_domain_block(domain, spec.target_dev, spec.new_capacity_bytes)
        else:
            await self._client.resize_pool_volume(spec.storage_pool_uuid, spec.volume_name, spec.new_capacity_bytes)
        return done(request, "disk-resized", state)

    async def clone_vm(self, request: CommandRequest) -> CommandResponse:
        """
        Clone a VM root disk (full copy or qcow2 linked backing clone) and define the target domain.

        :param request: ``VM_CLONE`` command.
        :return: The command outcome and any failure reason.
        """
        spec = request.vm_clone
        if spec is None or spec.source_pool_uuid not in self._pools or spec.target_pool_uuid not in self._pools:
            return failed(request, "not-approved", "source or target storage pool is not approved")
        if self._networks is not None and spec.network_uuid not in self._networks:
            return failed(request, "not-approved", "target network is not approved")

        existing = await self._lookup(request.libvirt_uuid)
        if existing is not None:
            state = RUNTIME_STATES.get(await self._client.get_domain_state(existing), VmRuntimeState.UNKNOWN)
            return done(request, "already-cloned", state)

        target_vol = f"virtbyte-{request.vm_id}-root.qcow2"
        await self._prepare_clone_volume(spec, target_vol)
        root_path = await self._client.get_pool_volume_path(spec.target_pool_uuid, target_vol)
        network = await self._client.lookup_network(spec.network_uuid)

        layout = Layout(
            name=spec.target_name,
            uuid=request.libvirt_uuid,
            vcpus=spec.vcpus,
            memory_mib=spec.memory_mib,
            hardware=spec.hardware,
            paths=Paths(root=root_path, data=[]),
            network=network.name or "",
            mac=spec.mac,
            kvm=await kvm_supported(self._client),
        )
        await self._client.define_domain(build_domain(layout))
        return done(request, "cloned", VmRuntimeState.STOPPED)

    async def _handle_disk_device(
        self, request: CommandRequest, domain: Domain, spec: HotPlugDeviceSpec
    ) -> CommandResponse | None:
        """
        Attach or detach a pool-backed disk XML device on ``domain``.

        :param request: hot-plug command.
        :param domain: target domain.
        :param spec: device action spec.
        """
        if spec.storage_pool_uuid is None or spec.storage_pool_uuid not in self._pools:
            return failed(request, "not-approved", "disk pool is not approved")
        if not spec.volume_name or not spec.target_dev:
            return failed(request, "refused", "volume_name and target_dev are required")

        if spec.action == "attach_disk":
            await self._ensure_disk_volume(spec.storage_pool_uuid, spec.volume_name, spec.size_gib or 1)
            path = await self._client.get_pool_volume_path(spec.storage_pool_uuid, spec.volume_name)
            await self._client.attach_domain_device(
                domain, build_disk_device(path, spec.target_dev, "qcow2", spec.hardware)
            )
            return None

        path = await self._client.get_pool_volume_path(spec.storage_pool_uuid, spec.volume_name)
        await self._client.detach_domain_device(
            domain, build_disk_device(path, spec.target_dev, "qcow2", spec.hardware)
        )
        return None

    async def _ensure_disk_volume(self, pool_uuid: UUID, name: str, size_gib: int) -> None:
        """
        Create a disk volume if a previous attempt has not already created it.

        :param pool_uuid: approved storage pool UUID.
        :param name: platform volume filename.
        :param size_gib: requested disk size in GiB.
        """
        try:
            await self._client.lookup_pool_volume(pool_uuid, name)
        except NoStorageVolumeError:
            vol = Volume(
                type="file",
                name=name,
                capacity=Capacity(value=size_gib * GIB, unit="bytes"),
                target=VolumeTarget(format=VolumeFormat(type="qcow2")),
            )
            await self._client.create_pool_volume(pool_uuid, vol)

    async def _handle_nic_device(
        self, request: CommandRequest, domain: Domain, spec: HotPlugDeviceSpec
    ) -> CommandResponse | None:
        """
        Attach or detach a network interface XML device on ``domain``.

        :param request: hot-plug command.
        :param domain: target domain.
        :param spec: device action spec.
        """
        if spec.nic is None:
            return failed(request, "refused", "nic spec is required")
        if self._networks is not None and spec.nic.network_uuid not in self._networks:
            return failed(request, "not-approved", "network is not approved")

        net = await self._client.lookup_network(spec.nic.network_uuid)
        iface = build_interface_device(ExtraInterface.from_spec(net.name or "", spec.nic))
        if spec.action == "attach_nic":
            await self._client.attach_domain_device(domain, iface)
        else:
            await self._client.detach_domain_device(domain, iface)
        return None

    async def _prepare_clone_volume(self, spec: VmCloneSpec, target_vol: str) -> None:
        """
        Create the clone root volume (full stream copy or qcow2 backing file linked clone).

        :param spec: clone specification.
        :param target_vol: new volume filename.
        """
        try:
            await self._client.lookup_pool_volume(spec.target_pool_uuid, target_vol)
            return
        except NoStorageVolumeError:
            pass

        capacity = spec.disk_gib * GIB
        if spec.linked:
            source_path = await self._client.get_pool_volume_path(spec.source_pool_uuid, spec.source_root_volume)
            vol = Volume(
                type="file",
                name=target_vol,
                capacity=Capacity(value=capacity, unit="bytes"),
                target=VolumeTarget(format=VolumeFormat(type="qcow2")),
                backing_store=VolumeBackingStore(path=source_path, format=VolumeFormat(type="qcow2")),
            )
            await self._client.create_pool_volume(spec.target_pool_uuid, vol)
            return

        full_vol = Volume(
            type="file",
            name=target_vol,
            capacity=Capacity(value=capacity, unit="bytes"),
            target=VolumeTarget(format=VolumeFormat(type="qcow2")),
        )
        await self._client.create_pool_volume(spec.target_pool_uuid, full_vol)
        reader = await self._client.download_pool_volume(spec.source_pool_uuid, spec.source_root_volume)
        writer = await self._client.upload_pool_volume(spec.target_pool_uuid, target_vol, 0, 0)
        try:
            async for chunk in read_chunks(reader.read, COPY_CHUNK):
                await writer.write(chunk)
        finally:
            await reader.close()
            await writer.close()

    async def _lookup(self, libvirt_uuid: UUID) -> Domain | None:
        """
        Look up a libvirt domain by UUID, returning ``None`` when absent.

        :param libvirt_uuid: domain UUID.
        """
        try:
            return await self._client.lookup_domain(libvirt_uuid)
        except NoDomainError:
            return None
