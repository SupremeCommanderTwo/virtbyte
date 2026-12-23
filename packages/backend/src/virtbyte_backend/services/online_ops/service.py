"""
Facade admission service for online VM operations: hot-plug, disk resize, and VM cloning.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.online_ops import (
    DiskResizeRequest,
    HotPlugCpuMemRequest,
    HotPlugDiskAttachRequest,
    HotPlugDiskDetachRequest,
    HotPlugNicAttachRequest,
    HotPlugNicDetachRequest,
    VmCloneRequest,
)
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.online_ops.disk_clone import DiskAndCloneCoordinator
from virtbyte_backend.services.online_ops.hot_plug import HotPlugCoordinator
from virtbyte_backend.services.online_ops.hot_plug_nics import HotPlugNicCoordinator
from virtbyte_backend.services.provisioning import ProvisioningService

__all__ = ["OnlineOpsService"]


class OnlineOpsService:
    """
    Admits hot-plug CPU/memory, hot-plug/unplug disk/NIC, disk growth and VM cloning tasks.
    """

    def __init__(self, session: AsyncSession, admission: Admission, provisioning: ProvisioningService) -> None:
        """
        Initialise the online operations service.

        :param session: request database session.
        :param admission: shared lock/quota/idempotency/task helper.
        :param provisioning: MAC allocation and placement helpers.
        """
        vms = ManagedVmRepository(session)
        storage = StorageRepository(session)
        self._hot_plug = HotPlugCoordinator(admission, provisioning, vms, storage)
        self._hot_plug_nics = HotPlugNicCoordinator(admission, provisioning, storage)
        self._disk_clone = DiskAndCloneCoordinator(admission, provisioning, vms, storage)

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
        return await self._hot_plug.hot_plug_cpu_mem(project_id, vm_id, body, context=context)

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
        return await self._hot_plug.attach_disk(project_id, vm_id, body, context=context)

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
        return await self._hot_plug.detach_disk(project_id, vm_id, body, context=context)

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
        return await self._hot_plug_nics.attach_nic(project_id, vm_id, body, context=context)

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
        return await self._hot_plug_nics.detach_nic(project_id, vm_id, body, context=context)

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
        return await self._disk_clone.resize_disk(project_id, vm_id, body, context=context)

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
        return await self._disk_clone.clone_vm(vm_ref, body, context=context, owner_user_id=owner_user_id)
