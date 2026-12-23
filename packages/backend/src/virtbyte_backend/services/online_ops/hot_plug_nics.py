"""
Shared online-ops validation helpers and live NIC hot-plug/unplug orchestration.
"""

from typing import Final
from uuid import UUID

from virtbyte_backend.domain.compute import fingerprint
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.domain.task_request import TaskRequest
from virtbyte_backend.errors import InvalidRequestError, NotManagedError
from virtbyte_backend.models import ManagedVm, NetworkPort, Node
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.online_ops import HotPlugNicAttachRequest, HotPlugNicDetachRequest
from virtbyte_backend.services.admission import Admission, require_current
from virtbyte_backend.services.management import require_live
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_contracts.agent import CAPABILITY_ONLINE_OPS
from virtbyte_contracts.commands import MAX_EXTRA_NICS, CommandKind, ExtraNicSpec, HardwareProfile, HotPlugDeviceSpec

__all__ = ["GIB", "MIB", "HotPlugNicCoordinator", "ready_online", "target_dev_for_slot"]

MIB: Final[int] = 1 << 20
GIB: Final[int] = 1 << 30


async def ready_online(admission: Admission, vm: ManagedVm, expected_generation: int) -> Node:
    """
    Verify a VM is live/adopted, generation-current, and hosted on an online-ops node.

    :param admission: shared VM/node readiness helper.
    :param vm: locked VM row.
    :param expected_generation: caller's optimistic generation.
    """
    require_live(vm)
    require_current(vm, expected_generation)
    return await admission.ready_node(vm.node_id, CommandKind.CLAIM, CAPABILITY_ONLINE_OPS)


def target_dev_for_slot(slot: int) -> str:
    """
    Map a 1-based data disk slot to libvirt target device name (``vdb``, ``vdc``, ...).

    :param slot: 1-based data disk slot.
    """
    return f"vd{chr(ord('a') + slot)}"


class HotPlugNicCoordinator:
    """
    Handles live extra-NIC attach and detach admission.
    """

    def __init__(
        self,
        admission: Admission,
        provisioning: ProvisioningService,
        storage: StorageRepository,
    ) -> None:
        """
        Initialize the NIC hot-plug coordinator.

        :param admission: shared lock/idempotency/task helper.
        :param provisioning: MAC allocation helper.
        :param storage: storage and port repository.
        """
        self._admission = admission
        self._provisioning = provisioning
        self._storage = storage

    async def attach_nic(
        self,
        project_id: UUID,
        vm_id: UUID,
        body: HotPlugNicAttachRequest,
        *,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Hot-plug an extra NIC on the VM's primary network.

        :param project_id: owning project id.
        :param vm_id: target VM id.
        :param body: NIC profile options and expected generation.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted task, including its replay status.
        """
        digest = fingerprint(op="hot_plug_attach_nic", vm=vm_id, body=body)
        await self._admission.lock_project(project_id)
        vm = await self._admission.lock_vm(project_id, vm_id)

        task_request = TaskRequest(context, "vm.hot_plug_attach_nic", digest)
        known = await self._admission.replayed(project_id, task_request)
        if known is not None:
            return TaskAccepted.of(known, replayed=True)

        node = await ready_online(self._admission, vm, body.expected_generation)
        ports = await self._storage.vm_ports(vm.id)
        primary = next((p for p in ports if p.slot == 0), None)
        if primary is None:
            raise NotManagedError(str(vm.id))

        extra_count = len([p for p in ports if p.slot > 0])
        if extra_count >= MAX_EXTRA_NICS:
            raise InvalidRequestError(f"maximum {MAX_EXTRA_NICS} extra NICs already attached")

        network = await self._storage.network(primary.network_id)
        if network is None:
            raise NotManagedError(str(vm.id))

        slot = max((p.slot for p in ports), default=0) + 1
        mac = await self._provisioning.free_mac()
        self._storage.add_ports(
            [NetworkPort(project_id=project_id, vm_id=vm.id, network_id=network.id, slot=slot, mac=mac)]
        )

        spec = HotPlugDeviceSpec(
            action="attach_nic",
            nic=ExtraNicSpec(
                slot=slot,
                network_uuid=network.network_uuid,
                mac=mac,
                model=body.model,
                queues=body.queues,
                mtu=body.mtu,
                link_state=body.link_state,
                vlan_id=body.vlan_id,
                security_group=body.security_group,
            ),
            hardware=HardwareProfile.model_validate(vm.hardware or {}),
        )
        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.HOT_PLUG_DEVICE, spec))
        self._admission.record(task, task_request, {"slot": slot, "mac": mac})
        return TaskAccepted.of(task, replayed=False)

    async def detach_nic(
        self,
        project_id: UUID,
        vm_id: UUID,
        body: HotPlugNicDetachRequest,
        *,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Detach an extra NIC from a VM.

        :param project_id: owning project id.
        :param vm_id: target VM id.
        :param body: NIC slot to remove and expected generation.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted task, including its replay status.
        """
        digest = fingerprint(op="hot_plug_detach_nic", vm=vm_id, body=body)
        await self._admission.lock_project(project_id)
        vm = await self._admission.lock_vm(project_id, vm_id)

        task_request = TaskRequest(context, "vm.hot_plug_detach_nic", digest)
        known = await self._admission.replayed(project_id, task_request)
        if known is not None:
            return TaskAccepted.of(known, replayed=True)

        node = await ready_online(self._admission, vm, body.expected_generation)
        ports = await self._storage.vm_ports(vm.id)
        target_port = next((p for p in ports if p.slot == body.slot), None)
        if target_port is None:
            raise InvalidRequestError(f"no extra NIC at slot {body.slot}")

        network = await self._storage.network(target_port.network_id)
        if network is None:
            raise NotManagedError(str(vm.id))

        spec = HotPlugDeviceSpec(
            action="detach_nic",
            nic=ExtraNicSpec(slot=body.slot, network_uuid=network.network_uuid, mac=target_port.mac),
            hardware=HardwareProfile.model_validate(vm.hardware or {}),
        )
        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.HOT_PLUG_DEVICE, spec))
        self._admission.record(task, task_request, {"slot": body.slot})
        return TaskAccepted.of(task, replayed=False)
