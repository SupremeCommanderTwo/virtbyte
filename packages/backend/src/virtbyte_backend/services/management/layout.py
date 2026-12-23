"""
VM room checks, disk layout inspection, attachment resolution, and extra-NIC MAC allocation.
"""

from dataclasses import dataclass
from typing import Final, TypedDict
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.placement import resize_refusal
from virtbyte_backend.domain.task_request import VmReservation
from virtbyte_backend.errors import (
    InvalidRequestError,
    NodeUnavailableError,
    NotManagedError,
    PlacementRefusedError,
    VmStateError,
)
from virtbyte_backend.models import DiskAttachment, ManagedVm, NetworkPort, Node, Project, StoragePool, VirtualDisk
from virtbyte_backend.repositories.isos import IsoRepository
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.management import Configuration
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_backend.services.provisioning.disks import reserve_attachment
from virtbyte_contracts.agent import CAPABILITY_RETAINED_DISKS
from virtbyte_contracts.commands import MAX_DATA_DISKS, AttachedDiskSpec, ExtraNicSpec
from virtbyte_contracts.storage import IsoSource

__all__ = ["MIB", "DiskCommandLayout", "DiskLayout", "ManagementLayout", "attached_spec"]

MIB: Final[int] = 1 << 20


class DiskCommandLayout(TypedDict):
    """
    Owned pool identity, disk counts and active attached retained disks of a VM.
    """

    storage_pool_uuid: UUID
    data_disk_count: int
    has_seed: bool
    attached_disks: list[AttachedDiskSpec]


@dataclass(frozen=True, slots=True)
class DiskLayout:
    """
    Resolved root storage pool and owned and attached disk layout.
    """

    pool: StoragePool
    data_disk_count: int
    has_seed: bool
    attached_disks: list[AttachedDiskSpec]

    @property
    def storage_pool_uuid(self) -> UUID:
        """
        Return the resolved storage pool's libvirt UUID.

        :return: The resolved storage pool's libvirt UUID.
        """
        return self.pool.pool_uuid

    def command_fields(self) -> DiskCommandLayout:
        """
        Return the disk layout fields carried in a command specification.

        :return: The disk layout fields carried in a command specification.
        """
        return DiskCommandLayout(
            storage_pool_uuid=self.storage_pool_uuid,
            data_disk_count=self.data_disk_count,
            has_seed=self.has_seed,
            attached_disks=self.attached_disks,
        )


class ManagementLayout:
    """
    Shared capacity, state, disk layout, and NIC/attachment resolution helpers for VM management.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        provisioning: ProvisioningService,
    ) -> None:
        """
        Initialise the VM layout helper.

        :param session: shared request database session.
        :param admission: quota and guest-state helper.
        :param provisioning: host facts and retained-disk validation helper.
        """
        self._admission = admission
        self._provisioning = provisioning
        self._vms = ManagedVmRepository(session)
        self._storage = StorageRepository(session)
        self._ops = IsoRepository(session)

    async def require_room(self, project: Project, vm: ManagedVm, node: Node, target: Configuration) -> None:
        """
        Refuse a size the project quota or the node cannot hold.

        :param project: the project, locked.
        :param vm: the VM being resized, locked.
        :param node: its node.
        :param target: the target configuration.
        :raises QuotaExceededError: naming the project limit.
        :raises PlacementRefusedError: naming the node's shortage.
        """
        await self._admission.require_quota(project, VmReservation(target.vcpus, target.memory_mib * MIB), replacing=vm)

        host = await self._provisioning.host_facts(node, exclude_vm=vm.id)
        refusal = resize_refusal(host, target.vcpus, target.memory_mib * MIB)
        if refusal is not None:
            raise PlacementRefusedError(refusal)

    async def require_stopped(self, vm: ManagedVm) -> None:
        """
        Require the last scan to show the guest stopped.

        :param vm: the VM.
        :raises VmStateError: if the guest is not observed stopped.
        """
        state = await self._admission.guest_state(vm)
        if state != "stopped":
            raise VmStateError(state or "unobserved")

    async def disk_layout(self, vm: ManagedVm, only: str | None = None, *, include_attached: bool = True) -> DiskLayout:
        """
        Describe a VM's owned volumes and optionally its attached retained disks.

        :param vm: the VM.
        :param only: describe only owned disks in this state.
        :param include_attached: whether to load active attached retained disk specs.
        :raises NotManagedError: if there is nothing to describe.
        :return: A VM's owned volumes and optionally its attached retained disks.
        """
        disks = await self._vms.disks(vm.id, state=only)
        root = next((disk for disk in disks if disk.role == "root"), None)
        pool = await self._storage.pool(root.pool_id) if root is not None else None
        if pool is None:
            raise NotManagedError(str(vm.id))

        attached_specs: list[AttachedDiskSpec] = []
        if include_attached:
            attached_specs = await self.current_attached_specs(vm)

        return DiskLayout(
            pool,
            sum(1 for disk in disks if disk.role == "data"),
            any(disk.role == "cloud_init" for disk in disks),
            attached_specs,
        )

    async def owned_disk_pools(self, vm: ManagedVm) -> dict[str, UUID]:
        """
        Map any owned VM volume located on a different pool than the root disk to its pool UUID.

        :param vm: managed VM.
        """
        disks = await self._vms.disks(vm.id)
        root = next((d for d in disks if d.role == "root"), None)
        if root is None:
            return {}

        pool_map: dict[str, UUID] = {}
        for disk in disks:
            if disk.pool_id == root.pool_id or disk.state == "RELEASED":
                continue

            pool = await self._storage.pool(disk.pool_id)
            if pool is not None:
                pool_map[disk.volume_name] = pool.pool_uuid

        return pool_map

    async def iso_source(self, vm: ManagedVm) -> IsoSource | None:
        """
        Return the wired ``IsoSource`` descriptor for a VM's mounted ISO library entry, if any.

        :param vm: managed VM.
        :return: The wired ``IsoSource`` descriptor for a VM's mounted ISO library entry, if any.
        """
        if vm.iso_image_id is None:
            return None

        iso = await self._ops.get_iso(vm.project_id, vm.iso_image_id)
        if iso is None or iso.state != "READY":
            return None

        return IsoSource(
            iso_id=iso.id,
            sha256=iso.sha256,
            file_bytes=iso.size_bytes,
            pool_uuid=iso.pool_uuid,
            volume_name=iso.volume_name,
        )

    async def current_attached_specs(self, vm: ManagedVm) -> list[AttachedDiskSpec]:
        """
        Build command descriptors for every active attached retained disk held by ``vm``.

        :param vm: the holding VM.
        :return: Command descriptors for every active attached retained disk held by ``vm``.
        """
        rows = await self._storage.active_attachments_for_vm(vm.id)
        if not rows:
            return []

        specs: list[AttachedDiskSpec] = []
        pool_cache: dict[UUID, StoragePool] = {}
        for att, disk in rows:
            pool = pool_cache.get(att.pool_id)
            if pool is None:
                loaded = await self._storage.pool(att.pool_id)
                if loaded is None:
                    raise NotManagedError(str(vm.id))

                pool = pool_cache[att.pool_id] = loaded

            specs.append(attached_spec(disk, pool, att.slot, att.epoch))

        return specs

    async def resolve_configure_attachments(
        self,
        vm: ManagedVm,
        node: Node,
        layout: DiskLayout,
        target: Configuration,
    ) -> list[AttachedDiskSpec]:
        """
        Preserve or update a VM's attached retained disk set during configure.

        :param vm: locked target VM.
        :param node: ready host node.
        :param layout: target VM root pool and existing owned data disks.
        :param target: requested configuration.
        """
        if target.attached_disk_ids is None:
            return await self.current_attached_specs(vm)

        if layout.data_disk_count + len(target.attached_disk_ids) > MAX_DATA_DISKS:
            raise InvalidRequestError(f"owned data disks and attached disks combined exceed {MAX_DATA_DISKS}")

        if CAPABILITY_RETAINED_DISKS not in node.capabilities:
            raise NodeUnavailableError("the node has not enabled retained disk attachment")

        root_pool = layout.pool
        current_rows = await self._storage.active_attachments_for_vm(vm.id)
        kept = {disk.id: (att, disk) for att, disk in current_rows}
        new_ids = [disk_id for disk_id in target.attached_disk_ids if disk_id not in kept]

        newly_locked = await self._provisioning.lock_and_validate_attachable_disks(
            vm.project_id, new_ids, required_pool_id=root_pool.id
        )
        new_by_id = {disk.id: disk for disk in newly_locked}
        if newly_locked:
            await self._provisioning.create_fences(vm.project_id, vm.id, newly_locked)

        specs: list[AttachedDiskSpec] = []
        new_attachments: list[DiskAttachment] = []
        for slot, disk_id in enumerate(target.attached_disk_ids, start=1):
            if disk_id in kept:
                att, disk = kept[disk_id]
                att.slot = slot
                specs.append(attached_spec(disk, root_pool, slot, att.epoch))
                continue

            disk = new_by_id[disk_id]
            new_attachments.append(reserve_attachment(disk, vm.project_id, vm.id, slot))
            specs.append(attached_spec(disk, root_pool, slot, disk.attachment_epoch))

        if new_attachments:
            self._storage.add_attachments(new_attachments)

        return specs

    async def resolve_extra_nics(self, vm: ManagedVm, target: Configuration) -> list[ExtraNicSpec]:
        """
        Reuse existing extra-NIC ports or allocate stable MACs on the primary network.

        :param vm: locked target VM.
        :param target: requested configuration.
        """
        requested = target.hardware.extra_nics
        ports = {port.slot: port for port in await self._storage.vm_ports(vm.id)}
        primary = ports.get(0)
        if primary is None:
            if requested:
                raise NotManagedError(str(vm.id))

            return []

        network = await self._storage.network(primary.network_id)
        if network is None:
            raise NotManagedError(str(vm.id))

        new_ports: list[NetworkPort] = []
        specs: list[ExtraNicSpec] = []
        for slot, nic in enumerate(requested, start=1):
            port = ports.get(slot)
            if port is None:
                mac = await self._provisioning.free_mac()
                port = NetworkPort(
                    project_id=vm.project_id, vm_id=vm.id, network_id=primary.network_id, slot=slot, mac=mac
                )
                new_ports.append(port)

            specs.append(ExtraNicSpec.from_profile(slot, network.network_uuid, port.mac, nic))

        if new_ports:
            self._storage.add_ports(new_ports)

        return specs

    async def require_not_fenced(self, vm: ManagedVm) -> None:
        """
        Refuse cleanup when any retained disk of ``vm`` was reused elsewhere.

        :param vm: locked deleted VM.
        :raises PlacementRefusedError: if cleanup is permanently retired.
        """
        if await self._storage.is_fenced(vm.id):
            raise PlacementRefusedError(
                "a retained disk from this VM was reattached elsewhere; cleanup is permanently retired"
            )

        owned_ids = [disk.id for disk in await self._vms.disks(vm.id)]
        if await self._storage.active_attachments_for_disks(owned_ids):
            raise PlacementRefusedError("a retained disk from this VM is currently attached to another VM")


def attached_spec(disk: VirtualDisk, pool: StoragePool, slot: int, epoch: int) -> AttachedDiskSpec:
    """
    Build one attached-disk command descriptor.

    :param disk: the retained virtual disk.
    :param pool: its storage pool.
    :param slot: target attachment slot starting at 1.
    :param epoch: active attachment epoch.
    :return: One attached-disk command descriptor.
    """
    return AttachedDiskSpec(
        disk_id=disk.id,
        source_vm_id=disk.origin_vm_id,
        pool_uuid=pool.pool_uuid,
        volume_name=disk.volume_name,
        slot=slot,
        attachment_epoch=epoch,
        capacity_bytes=disk.capacity_bytes,
    )
