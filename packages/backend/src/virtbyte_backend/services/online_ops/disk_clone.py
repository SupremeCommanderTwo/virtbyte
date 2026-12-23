"""
Online/offline disk growth and VM cloning admission helpers.
"""

from dataclasses import dataclass
from uuid import UUID, uuid7

from virtbyte_backend.domain.compute import UserResourceUsage, fingerprint
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.domain.task_request import TaskRequest, VmReservation
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import DiskNotFoundError, InvalidRequestError, NotManagedError, PlacementRefusedError
from virtbyte_backend.models import ManagedVm, Network, NetworkPort, Node, StoragePool, VirtualDisk
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.online_ops import DiskResizeRequest, VmCloneRequest
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.online_ops.hot_plug_nics import GIB, MIB, ready_online, target_dev_for_slot
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_contracts.commands import CommandKind, DiskResizeSpec, HardwareProfile, VmCloneSpec

__all__ = ["DiskAndCloneCoordinator"]


@dataclass(frozen=True, slots=True)
class ClonePlacement:
    """
    Source root disk and resolved destination storage and network.
    """

    root_disk: VirtualDisk
    source_pool: StoragePool
    target_pool: StoragePool
    network: Network


class DiskAndCloneCoordinator:
    """
    Handles disk capacity resize and full/linked VM cloning operations.
    """

    def __init__(
        self,
        admission: Admission,
        provisioning: ProvisioningService,
        vms: ManagedVmRepository,
        storage: StorageRepository,
    ) -> None:
        """
        Initialise the disk resize and clone coordinator.

        :param admission: shared lock/quota/idempotency/task helper.
        :param provisioning: MAC allocation helper.
        :param vms: VM repository.
        :param storage: storage and port repository.
        """
        self._admission = admission
        self._provisioning = provisioning
        self._vms = vms
        self._storage = storage

    async def resize_disk(
        self,
        project_id: UUID,
        vm_id: UUID,
        body: DiskResizeRequest,
        *,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Grow an owned root or data disk online or offline.

        :param project_id: owning project id.
        :param vm_id: target VM id.
        :param body: disk id, new capacity in GiB and expected generation.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted task, including its replay status.
        """
        digest = fingerprint(op="disk_resize", vm=vm_id, body=body)
        await self._admission.lock_project(project_id)
        vm = await self._admission.lock_vm(project_id, vm_id)

        task_request = TaskRequest(context, "vm.disk_resize", digest)
        known = await self._admission.replayed(project_id, task_request)
        if known is not None:
            return TaskAccepted.of(known, replayed=True)

        node = await ready_online(self._admission, vm, body.expected_generation)
        spec = await self._resize_spec(vm, body)
        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.DISK_RESIZE, spec))
        self._admission.record(task, task_request, {"new_capacity_gib": body.new_capacity_gib})
        return TaskAccepted.of(task, replayed=False)

    async def clone_vm(
        self,
        vm_ref: VmRef,
        body: VmCloneRequest,
        *,
        context: OperationContext,
        owner_user_id: UUID | None = None,
    ) -> TaskAccepted:
        """
        Clone an existing managed VM root volume into a new VM (full copy or linked clone).
        :param vm_ref: project-scoped VM identity.

        :param body: target name, clone mode, optional target pool and expected generation.
        :param context: actor, request correlation ID, and idempotency key.
        :param owner_user_id: optional creator user UUID recorded on the cloned resources.
        :return: The accepted task, including its replay status.
        """
        digest = fingerprint(op="vm_clone", vm=vm_ref.vm_id, body=body)
        project = await self._admission.lock_project(vm_ref.project_id)
        source_vm = await self._admission.lock_vm(vm_ref.project_id, vm_ref.vm_id)

        task_request = TaskRequest(context, "vm.clone", digest)
        known = await self._admission.replayed(vm_ref.project_id, task_request)
        if known is not None:
            return TaskAccepted.of(known, replayed=True)

        node = await ready_online(self._admission, source_vm, body.expected_generation)
        disks = await self._vms.disks(source_vm.id)
        root_disk = next((d for d in disks if d.role == "root"), None)

        ports = await self._storage.vm_ports(source_vm.id)
        primary_port = next((p for p in ports if p.slot == 0), None)
        if root_disk is None or primary_port is None:
            raise NotManagedError(str(source_vm.id))

        effective_owner = owner_user_id if owner_user_id is not None else source_vm.owner_user_id
        await self._admission.require_quota(
            project,
            VmReservation(source_vm.vcpus, source_vm.memory_bytes, root_disk.capacity_bytes),
            owner_user_id=effective_owner,
        )

        placement = await self._clone_placement(root_disk, primary_port, body, node)
        target_vm, spec = await self._reserve_clone(source_vm, body, placement, effective_owner)
        task = await self._admission.queue(target_vm, node, TaskIntent(CommandKind.VM_CLONE, spec))
        self._admission.record(task, task_request, {"source_vm_id": str(source_vm.id), "linked": body.linked})
        return TaskAccepted.of(task, replayed=False)

    async def _resize_spec(self, vm: ManagedVm, body: DiskResizeRequest) -> DiskResizeSpec:
        """
        Validate the owned disk, capacity and quota, then describe its resize operation.

        :param vm: Managed VM locked by admission.
        :param body: Requested disk and new capacity.
        :raises DiskNotFoundError: If the selected disk is not an owned root or data disk.
        :raises InvalidRequestError: If the new capacity does not grow the disk.
        :raises NotManagedError: If its storage pool is missing.
        :raises PlacementRefusedError: If the pool lacks capacity.
        :return: Agent disk-resize command specification.
        """
        disks = await self._vms.disks(vm.id)
        disk = next((d for d in disks if d.id == body.disk_id and d.role in ("root", "data")), None)
        if disk is None:
            raise DiskNotFoundError(str(body.disk_id))

        new_bytes = body.new_capacity_gib * GIB
        if new_bytes <= disk.capacity_bytes:
            raise InvalidRequestError("new capacity must be strictly larger than current capacity")

        pool = await self._storage.pool(disk.pool_id)
        if pool is None:
            raise NotManagedError(str(vm.id))

        delta = new_bytes - disk.capacity_bytes
        if pool.available_bytes < delta:
            raise PlacementRefusedError("target pool lacks free space for disk resize")

        await self._admission.require_user_quota(
            disk.owner_user_id if disk.owner_user_id is not None else vm.owner_user_id,
            vm.project_id,
            UserResourceUsage(disk_bytes=delta),
        )

        target_dev = "vda" if disk.role == "root" else target_dev_for_slot(disk.slot)
        return DiskResizeSpec(
            storage_pool_uuid=pool.pool_uuid,
            volume_name=disk.volume_name,
            target_dev=target_dev,
            new_capacity_bytes=new_bytes,
        )

    async def _clone_placement(
        self, root_disk: VirtualDisk, primary_port: NetworkPort, body: VmCloneRequest, node: Node
    ) -> ClonePlacement:
        """
        Resolve the clone's source pool, target pool and primary network.

        :param root_disk: Source VM root disk.
        :param primary_port: Source VM primary network port.
        :param body: Requested clone destination.
        :param node: Host that admitted the clone.
        :raises PlacementRefusedError: If the storage or network cannot be used on this host.
        :return: Resolved clone placement.
        """
        source_pool = await self._storage.pool(root_disk.pool_id)
        target_pool = await self._storage.pool(body.target_pool_id or root_disk.pool_id)
        network = await self._storage.network(primary_port.network_id)
        if source_pool is None or target_pool is None:
            raise PlacementRefusedError("source pool, target pool or network unavailable on host node")

        if network is None or target_pool.node_id != node.id:
            raise PlacementRefusedError("source pool, target pool or network unavailable on host node")

        return ClonePlacement(root_disk, source_pool, target_pool, network)

    async def _reserve_clone(
        self, source_vm: ManagedVm, body: VmCloneRequest, placement: ClonePlacement, effective_owner: UUID | None
    ) -> tuple[ManagedVm, VmCloneSpec]:
        """
        Reserve the cloned VM and its storage/network resources in the active transaction.

        :param source_vm: Source VM locked by admission.
        :param body: Clone options.
        :param placement: Resolved root volume, pools and network.
        :param effective_owner: Owner of the target resources.
        :return: Reserved target VM and corresponding agent command specification.
        """
        target_vm_id = uuid7()
        mac = await self._provisioning.free_mac()
        hw = HardwareProfile.model_validate(source_vm.hardware or {})

        target_vm = ManagedVm(
            id=target_vm_id,
            project_id=source_vm.project_id,
            owner_user_id=effective_owner,
            node_id=placement.target_pool.node_id,
            libvirt_uuid=target_vm_id,
            name=body.name.strip(),
            vcpus=source_vm.vcpus,
            memory_bytes=source_vm.memory_bytes,
            hardware=hw.model_dump(mode="json"),
            adopted=False,
            origin="provisioned",
        )
        await self._vms.add(target_vm)

        self._storage.add_disks(
            [
                VirtualDisk(
                    project_id=source_vm.project_id,
                    owner_user_id=effective_owner,
                    vm_id=target_vm.id,
                    origin_vm_id=target_vm.id,
                    pool_id=placement.target_pool.id,
                    volume_name=f"virtbyte-{target_vm.id}-root.qcow2",
                    role="root",
                    slot=0,
                    capacity_bytes=placement.root_disk.capacity_bytes,
                )
            ]
        )
        self._storage.add_ports(
            [
                NetworkPort(
                    project_id=source_vm.project_id,
                    owner_user_id=effective_owner,
                    vm_id=target_vm.id,
                    network_id=placement.network.id,
                    slot=0,
                    mac=mac,
                )
            ]
        )

        spec = VmCloneSpec(
            source_vm_id=source_vm.id,
            source_root_volume=placement.root_disk.volume_name,
            source_pool_uuid=placement.source_pool.pool_uuid,
            target_name=_libvirt_safe_name(body.name, target_vm.id),
            target_pool_uuid=placement.target_pool.pool_uuid,
            network_uuid=placement.network.network_uuid,
            mac=mac,
            vcpus=source_vm.vcpus,
            memory_mib=max(64, source_vm.memory_bytes // MIB),
            disk_gib=max(1, placement.root_disk.capacity_bytes // GIB),
            linked=body.linked,
            hardware=hw,
        )
        return target_vm, spec


def _libvirt_safe_name(name: str, target_vm_id: UUID) -> str:
    """
    Derive a valid libvirt domain name from user display name or UUID prefix.

    :param name: user display name.
    :param target_vm_id: target VM UUID.
    """
    cleaned = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in name.strip())[:48].strip(".-_")
    if not cleaned or not cleaned[0].isalnum():
        return f"vm-{str(target_vm_id)[:8]}"

    return cleaned
