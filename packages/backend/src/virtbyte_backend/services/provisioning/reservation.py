"""
Database reservation and ``ProvisionSpec`` creation for newly placed VMs.
"""

from dataclasses import dataclass
from typing import Final
from uuid import UUID, uuid4

from pydantic import TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.placement import GIB
from virtbyte_backend.domain.storage import apply_policy_defaults
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.models import (
    DiskAttachment,
    ImageVersion,
    IsoImage,
    ManagedVm,
    Network,
    NetworkPort,
    Node,
    OperationTask,
    StoragePolicy,
    StoragePool,
    VirtualDisk,
)
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.tasks import new_task
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.provisioning import VmSpec
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.provisioning.disks import ProvisioningDisks, reserve_attachment
from virtbyte_contracts.commands import (
    MAX_SEED_BYTES,
    AttachedDiskSpec,
    CommandKind,
    DataDiskSpec,
    ExtraNicSpec,
    ImageSource,
    ProvisionSpec,
)
from virtbyte_contracts.storage import DiskCacheKind, DiskDiscardKind, IsoSource

__all__ = ["MIB", "Candidate", "PlacementResources", "ProvisioningReservation"]

MIB: Final[int] = 1 << 20

type Candidate = tuple[Node, StoragePool, Network]


@dataclass(frozen=True, slots=True)
class PlacementResources:
    """
    Selected and validated resources for creating a VM.
    """

    image: ImageVersion | None
    iso: IsoImage | None
    policy: StoragePolicy | None
    candidate: Candidate
    attached: list[VirtualDisk]


class ProvisioningReservation:
    """
    Creates the ``ManagedVm``, ports, owned disks, retained-disk attachments, and task rows.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        disks: ProvisioningDisks,
        clock: Clock,
    ) -> None:
        """
        Initialise the reservation builder.

        :param session: shared request database session.
        :param admission: task insertion helper.
        :param disks: disk fence and MAC allocation helper.
        :param clock: current UTC clock.
        """
        self._admission = admission
        self._vms = ManagedVmRepository(session)
        self._storage = StorageRepository(session)
        self._disks = disks
        self._clock = clock

    async def reserve(
        self,
        project_id: UUID,
        new: VmSpec,
        resources: PlacementResources,
        *,
        owner_user_id: UUID | None = None,
    ) -> OperationTask:
        """
        Create the VM, its ports, owned disks, disk attachments, fences and provisioning task.

        :param project_id: the project.
        :param new: the VM.
        :param resources: selected placement and validated media, policy and disks.
        :param owner_user_id: optional creator user UUID stamped on VM, ports, and disks.
        """
        node, pool, network = resources.candidate
        image, iso, policy = resources.image, resources.iso, resources.policy
        effective_hw = new.hardware
        if policy is not None:
            effective_hw = apply_policy_defaults(
                new.hardware,
                disk_cache=TypeAdapter(DiskCacheKind | None).validate_python(policy.disk_cache, strict=True),
                disk_discard=TypeAdapter(DiskDiscardKind | None).validate_python(policy.disk_discard, strict=True),
            )

        vm = ManagedVm(
            project_id=project_id,
            owner_user_id=owner_user_id,
            node_id=node.id,
            libvirt_uuid=uuid4(),
            name=new.name,
            vcpus=new.vcpus,
            memory_bytes=new.memory_mib * MIB,
            image_version_id=image.id if image else None,
            iso_image_id=iso.id if iso else None,
            storage_policy_id=policy.id if policy else None,
            hardware=effective_hw.model_dump(mode="json"),
            origin="provisioned",
        )
        await self._vms.add(vm)

        mac = await self._disks.free_mac()
        ports, extra_nics = await self._reserve_ports(vm, network, new, mac)
        self._storage.add_ports(ports)
        self._storage.add_disks(_disk_rows(vm, pool, new))
        attached_specs = await self._reserve_attachments(project_id, vm.id, pool, resources.attached)

        iso_source = None
        if iso is not None:
            iso_source = IsoSource(
                iso_id=iso.id,
                sha256=iso.sha256,
                file_bytes=iso.size_bytes,
                pool_uuid=iso.pool_uuid,
                volume_name=iso.volume_name,
            )

        spec = ProvisionSpec(
            name=new.name,
            vcpus=new.vcpus,
            memory_mib=new.memory_mib,
            disk_gib=new.disk_gib,
            storage_pool_uuid=pool.pool_uuid,
            network_uuid=network.network_uuid,
            mac=mac,
            image=_image_source(image),
            linked_clone=new.linked_clone,
            iso=iso_source,
            cloud_init=new.cloud_init,
            hardware=effective_hw,
            data_disks=[DataDiskSpec(size_gib=size) for size in new.data_disk_gib],
            attached_disks=attached_specs,
            extra_nics=extra_nics,
        )
        task = new_task(vm, node, TaskIntent(CommandKind.PROVISION, spec), self._clock())
        await self._admission.add_task(task)
        return task

    async def _reserve_ports(
        self, vm: ManagedVm, network: Network, new: VmSpec, primary_mac: str
    ) -> tuple[list[NetworkPort], list[ExtraNicSpec]]:
        """
        Build primary and extra NIC port rows along with command specs.

        :param vm: the VM row.
        :param network: approved network.
        :param new: the VM spec.
        :param primary_mac: allocated primary MAC address.
        :return: Primary and extra NIC port rows along with command specs.
        """
        ports = [_network_port(vm, network, 0, primary_mac)]
        extra_specs: list[ExtraNicSpec] = []
        for slot, nic in enumerate(new.hardware.extra_nics, start=1):
            extra_mac = await self._disks.free_mac()
            ports.append(_network_port(vm, network, slot, extra_mac))
            extra_specs.append(ExtraNicSpec.from_profile(slot, network.network_uuid, extra_mac, nic))

        return ports, extra_specs

    async def _reserve_attachments(
        self, project_id: UUID, vm_id: UUID, pool: StoragePool, attached: list[VirtualDisk]
    ) -> list[AttachedDiskSpec]:
        """
        Reserve retained disk attachments, advance epochs and record permanent source fences.

        :param project_id: the project.
        :param vm_id: target VM.
        :param pool: target storage pool.
        :param attached: locked retained disks.
        """
        if not attached:
            return []

        await self._disks.create_fences(project_id, vm_id, attached)
        attachments: list[DiskAttachment] = []
        specs: list[AttachedDiskSpec] = []

        for slot, disk in enumerate(attached, start=1):
            attachments.append(reserve_attachment(disk, project_id, vm_id, slot))
            specs.append(_attached_spec(disk, pool, slot))

        self._storage.add_attachments(attachments)
        return specs


def _network_port(vm: ManagedVm, network: Network, slot: int, mac: str) -> NetworkPort:
    """
    Reserve one of the VM's NICs on the approved network.

    :param vm: the VM row.
    :param network: the approved network.
    :param slot: NIC slot, zero for the primary interface.
    :param mac: allocated MAC address.
    """
    return NetworkPort(
        project_id=vm.project_id,
        owner_user_id=vm.owner_user_id,
        vm_id=vm.id,
        network_id=network.id,
        slot=slot,
        mac=mac,
    )


def _attached_spec(disk: VirtualDisk, pool: StoragePool, slot: int) -> AttachedDiskSpec:
    """
    Describe the fenced disk attachment for the agent.

    :param disk: locked retained disk with its updated attachment epoch.
    :param pool: approved target storage pool.
    :param slot: target disk slot.
    :return: The fenced disk attachment for the agent.
    """
    return AttachedDiskSpec(
        disk_id=disk.id,
        source_vm_id=disk.origin_vm_id,
        pool_uuid=pool.pool_uuid,
        volume_name=disk.volume_name,
        slot=slot,
        attachment_epoch=disk.attachment_epoch,
        capacity_bytes=disk.capacity_bytes,
    )


@dataclass(frozen=True, slots=True)
class _DiskReservation:
    """
    One owned disk's role, slot and requested capacity.
    """

    role: str
    slot: int
    capacity: int


def _disk_rows(vm: ManagedVm, pool: StoragePool, new: VmSpec) -> list[VirtualDisk]:
    """
    Build reservations for the root disk, each data disk and the seed media.

    :param vm: the VM, already flushed.
    :param pool: approved storage pool.
    :param new: VM request.
    :return: Reservations for the root disk, each data disk and the seed media.
    """
    rows = [_disk_row(vm, pool, _DiskReservation("root", 0, new.disk_gib * GIB))]
    rows.extend(
        _disk_row(vm, pool, _DiskReservation("data", slot, size * GIB))
        for slot, size in enumerate(new.data_disk_gib, start=1)
    )
    if new.cloud_init:
        rows.append(_disk_row(vm, pool, _DiskReservation("cloud_init", 0, MAX_SEED_BYTES)))

    return rows


def _disk_row(vm: ManagedVm, pool: StoragePool, reservation: _DiskReservation) -> VirtualDisk:
    """
    Build one disk reservation.

    :param vm: the VM, already flushed.
    :param pool: approved storage pool.
    :param reservation: requested disk role, slot and capacity.
    :return: One disk reservation.
    """
    role, slot = reservation.role, reservation.slot
    names = {"root": "root.qcow2", "data": f"data{slot}.qcow2", "cloud_init": "seed.iso"}
    return VirtualDisk(
        project_id=vm.project_id,
        owner_user_id=vm.owner_user_id,
        vm_id=vm.id,
        origin_vm_id=vm.id,
        pool_id=pool.id,
        volume_name=f"virtbyte-{vm.id}-{names[role]}",
        role=role,
        slot=slot,
        attachment_epoch=1,
        capacity_bytes=reservation.capacity,
        image_version_id=vm.image_version_id if role == "root" else None,
    )


def _image_source(image: ImageVersion | None) -> ImageSource | None:
    """
    Describe the image artifact for the agent.

    :param image: the READY image, if any.
    :return: The image artifact for the agent.
    """
    if image is None or image.sha256 is None:
        return None

    return ImageSource(
        sha256=image.sha256,
        file_bytes=image.file_bytes or 0,
        virtual_bytes=image.virtual_bytes or 0,
        pool_uuid=image.pool_uuid,
        volume_name=image.volume_name,
    )
