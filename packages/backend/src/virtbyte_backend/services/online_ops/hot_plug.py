"""
Hot-plug CPU/memory and live disk attach/detach admission helpers.
"""

from uuid import UUID

from virtbyte_backend.domain.compute import UserResourceUsage, fingerprint
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.placement import resize_refusal
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.domain.task_request import TaskRequest, VmReservation
from virtbyte_backend.errors import (
    DiskNotFoundError,
    InvalidRequestError,
    NotManagedError,
    PlacementRefusedError,
    VmStateError,
)
from virtbyte_backend.models import ManagedVm, StoragePool, VirtualDisk
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.online_ops import (
    HotPlugCpuMemRequest,
    HotPlugDiskAttachRequest,
    HotPlugDiskDetachRequest,
)
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.online_ops.hot_plug_nics import GIB, MIB, ready_online, target_dev_for_slot
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_backend.services.provisioning.disks import reserve_attachment
from virtbyte_contracts.commands import (
    MAX_DATA_DISKS,
    CommandKind,
    HardwareProfile,
    HotPlugCpuMemSpec,
    HotPlugDeviceSpec,
)

__all__ = ["HotPlugCoordinator"]


class HotPlugCoordinator:
    """
    Handles online CPU/memory resize and live disk hot-plug and unplug requests.
    """

    def __init__(
        self,
        admission: Admission,
        provisioning: ProvisioningService,
        vms: ManagedVmRepository,
        storage: StorageRepository,
    ) -> None:
        """
        Initialise the compute/disk hot-plug coordinator.

        :param admission: shared lock/quota/idempotency/task helper.
        :param provisioning: placement facts and retained disk validation helper.
        :param vms: VM repository.
        :param storage: storage and port repository.
        """
        self._admission = admission
        self._provisioning = provisioning
        self._vms = vms
        self._storage = storage

    async def hot_plug_cpu_mem(
        self,
        project_id: UUID,
        vm_id: UUID,
        body: HotPlugCpuMemRequest,
        *,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Queue an online vCPU and/or memory resize on a running platform-created VM.

        :param project_id: owning project id.
        :param vm_id: target VM id.
        :param body: desired vCPU count and/or memory MiB plus expected generation.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted task, including its replay status.
        """
        digest = fingerprint(op="hot_plug_cpu_mem", vm=vm_id, body=body)
        project = await self._admission.lock_project(project_id)
        vm = await self._admission.lock_vm(project_id, vm_id)

        task_request = TaskRequest(context, "vm.hot_plug_cpu_mem", digest)
        known = await self._admission.replayed(project_id, task_request)
        if known is not None:
            return TaskAccepted.of(known, replayed=True)

        node = await ready_online(self._admission, vm, body.expected_generation)
        if await self._admission.guest_state(vm) != "running":
            raise VmStateError("online CPU/memory hot-plug requires a running VM")

        new_vcpus = body.vcpus if body.vcpus is not None else vm.vcpus
        new_memory_bytes = body.memory_mib * MIB if body.memory_mib is not None else vm.memory_bytes
        await self._admission.require_quota(project, VmReservation(new_vcpus, new_memory_bytes), replacing=vm)

        host = await self._provisioning.host_facts(node, exclude_vm=vm.id)
        refusal = resize_refusal(host, new_vcpus, new_memory_bytes)
        if refusal is not None:
            raise PlacementRefusedError(refusal)

        spec = HotPlugCpuMemSpec(vcpus=body.vcpus, memory_mib=body.memory_mib)
        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.HOT_PLUG_CPU_MEM, spec))
        self._admission.record(task, task_request, {"vcpus": body.vcpus, "memory_mib": body.memory_mib})
        return TaskAccepted.of(task, replayed=False)

    async def attach_disk(
        self,
        project_id: UUID,
        vm_id: UUID,
        body: HotPlugDiskAttachRequest,
        *,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Hot-plug an existing retained disk or newly created blank data volume onto a VM.

        :param project_id: owning project id.
        :param vm_id: target VM id.
        :param body: existing disk id or new disk size in GiB.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted task, including its replay status.
        """
        digest = fingerprint(op="hot_plug_attach_disk", vm=vm_id, body=body)
        await self._admission.lock_project(project_id)
        vm = await self._admission.lock_vm(project_id, vm_id)

        task_request = TaskRequest(context, "vm.hot_plug_attach_disk", digest)
        known = await self._admission.replayed(project_id, task_request)
        if known is not None:
            return TaskAccepted.of(known, replayed=True)

        node = await ready_online(self._admission, vm, body.expected_generation)
        disks = await self._vms.disks(vm.id)
        data_slots = [d for d in disks if d.role == "data"]
        if len(data_slots) >= MAX_DATA_DISKS:
            raise InvalidRequestError(f"maximum {MAX_DATA_DISKS} data disks already present")

        slot = max((d.slot for d in data_slots), default=0) + 1
        target_dev = target_dev_for_slot(slot)
        pool, disk = await self._prepare_attach_disk(vm, body, slot)

        spec = HotPlugDeviceSpec(
            action="attach_disk",
            storage_pool_uuid=pool.pool_uuid,
            volume_name=disk.volume_name,
            size_gib=max(1, disk.capacity_bytes // GIB),
            target_dev=target_dev,
            hardware=HardwareProfile.model_validate(vm.hardware or {}),
        )
        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.HOT_PLUG_DEVICE, spec))
        self._admission.record(task, task_request, {"volume": disk.volume_name})
        return TaskAccepted.of(task, replayed=False)

    async def detach_disk(
        self,
        project_id: UUID,
        vm_id: UUID,
        body: HotPlugDiskDetachRequest,
        *,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Detach a non-root data or attached disk from a VM.

        :param project_id: owning project id.
        :param vm_id: target VM id.
        :param body: disk id to detach and expected generation.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted task, including its replay status.
        """
        digest = fingerprint(op="hot_plug_detach_disk", vm=vm_id, body=body)
        await self._admission.lock_project(project_id)
        vm = await self._admission.lock_vm(project_id, vm_id)

        task_request = TaskRequest(context, "vm.hot_plug_detach_disk", digest)
        known = await self._admission.replayed(project_id, task_request)
        if known is not None:
            return TaskAccepted.of(known, replayed=True)

        node = await ready_online(self._admission, vm, body.expected_generation)
        disks = await self._vms.disks(vm.id)
        disk = next((d for d in disks if d.id == body.disk_id and d.role == "data"), None)
        if disk is None:
            raise DiskNotFoundError(str(body.disk_id))

        pool = await self._storage.pool(disk.pool_id)
        if pool is None:
            raise NotManagedError(str(vm.id))

        spec = HotPlugDeviceSpec(
            action="detach_disk",
            storage_pool_uuid=pool.pool_uuid,
            volume_name=disk.volume_name,
            target_dev=target_dev_for_slot(disk.slot),
            hardware=HardwareProfile.model_validate(vm.hardware or {}),
        )
        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.HOT_PLUG_DEVICE, spec))
        self._admission.record(task, task_request, {"disk_id": str(disk.id)})
        return TaskAccepted.of(task, replayed=False)

    async def _prepare_attach_disk(
        self, vm: ManagedVm, body: HotPlugDiskAttachRequest, slot: int
    ) -> tuple[StoragePool, VirtualDisk]:
        """
        Resolve or allocate a data disk and create a RESERVED attachment row for hot-plugging.

        :param vm: target VM.
        :param body: request identifying retained disk or new size.
        :param slot: data disk slot number.
        """
        disks = await self._vms.disks(vm.id)
        root = next((d for d in disks if d.role == "root"), None)
        if root is None:
            raise NotManagedError(str(vm.id))

        pool = await self._storage.pool(root.pool_id)
        if pool is None:
            raise NotManagedError(str(vm.id))

        if body.disk_id is not None:
            locked = await self._provisioning.lock_and_validate_attachable_disks(
                vm.project_id, [body.disk_id], required_pool_id=root.pool_id
            )
            await self._provisioning.create_fences(vm.project_id, vm.id, locked)
            disk = locked[0]
            self._storage.add_attachments([reserve_attachment(disk, vm.project_id, vm.id, slot)])
            return pool, disk

        cap_bytes = (body.size_gib or 1) * GIB
        await self._admission.require_user_quota(
            vm.owner_user_id, vm.project_id, UserResourceUsage(disk_bytes=cap_bytes)
        )

        disk = VirtualDisk(
            project_id=vm.project_id,
            owner_user_id=vm.owner_user_id,
            vm_id=vm.id,
            origin_vm_id=vm.id,
            pool_id=pool.id,
            volume_name=f"virtbyte-{vm.id}-data{slot}.qcow2",
            role="data",
            slot=slot,
            capacity_bytes=cap_bytes,
            state="RESERVED",
        )
        self._storage.add_disks([disk])
        return pool, disk
