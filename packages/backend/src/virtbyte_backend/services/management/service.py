"""
Admit the commands that change or remove an existing, platform-made VM.
"""

from typing import Final
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.compute import TaskStatus, fingerprint
from virtbyte_backend.domain.operation_context import AuditContext, OperationContext
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.domain.task_request import TaskRequest
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import InvalidRequestError, NodeUnavailableError, NotManagedError
from virtbyte_backend.models import ManagedVm, Node, Project
from virtbyte_backend.repositories.tasks import TaskRepository
from virtbyte_backend.schemas.compute import ManagedVmView, TaskAccepted
from virtbyte_backend.schemas.management import (
    CleanupRequest,
    Configuration,
    DeleteRequest,
    ForceStopRequest,
    RenameRequest,
)
from virtbyte_backend.services.admission import Admission, require_current
from virtbyte_backend.services.compute import ComputeService
from virtbyte_backend.services.management.guards import clean_reason, require_live, require_name
from virtbyte_backend.services.management.layout import MIB, DiskLayout, ManagementLayout
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_contracts.agent import (
    CAPABILITY_CLEANUP,
    CAPABILITY_CONFIGURE,
    CAPABILITY_DELETE,
    CAPABILITY_FORCE_STOP,
    CAPABILITY_REBOOT,
)
from virtbyte_contracts.commands import CleanupSpec, CommandKind, ConfigureSpec, DeleteSpec, ExtraNicSpec
from virtbyte_contracts.storage import IsoSource

__all__ = ["ManagementService"]

MAX_NAME_LENGTH: Final[int] = 128

DEFAULT_FORCE_STOP_DELAY_SECONDS: Final = 0


class ManagementService:
    """
    Creates the durable tasks for force-stop, configure, delete and cleanup.
    """

    # layout-parameters: VM management composes the transaction, admission, compute, placement and clock services.
    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        compute: ComputeService,
        provisioning: ProvisioningService,
        clock: Clock,
    ) -> None:
        """
        Create the service.

        :param session: the request's database session; the caller commits it.
        :param admission: VM locks, node readiness, quotas, idempotency and task records.
        :param compute: reads a VM back as the API shows it.
        :param provisioning: capacity facts and retained disk helpers.
        :param clock: the source of the current time.
        """
        self._admission = admission
        self._compute = compute
        self._tasks = TaskRepository(session)
        self._clock = clock

        self._layout = ManagementLayout(session, admission, provisioning)

    async def rename(self, project_id: UUID, vm_id: UUID, *, body: RenameRequest, audit: AuditContext) -> ManagedVmView:
        """
        Change the label the platform shows; the libvirt name never changes.

        :param project_id: the project.
        :param vm_id: the VM.
        :param body: the requested operation parameters.
        :param audit: actor and request correlation ID.

        :raises InvalidRequestError: if the label is empty or too long.
        :raises GenerationConflictError: if the VM changed.
        :raises NotManagedError: if the VM is deleted.
        """
        label = body.display_name.strip()
        if not 1 <= len(label) <= MAX_NAME_LENGTH:
            raise InvalidRequestError("the name must be 1 to 128 characters")

        vm = await self._admission.lock_vm(project_id, vm_id)
        require_current(vm, body.expected_generation)
        if vm.deleted_at is not None:
            raise NotManagedError(str(vm_id))

        vm.display_name = label
        vm.generation += 1
        self._tasks.vm_event(VmRef(project_id, vm.id), audit=audit, action="vm.rename", details={"display_name": label})
        return await self._compute.get_vm(project_id, vm.id)

    async def force_stop(
        self,
        vm_ref: VmRef,
        *,
        body: ForceStopRequest,
        context: OperationContext,
        delay_seconds: int = DEFAULT_FORCE_STOP_DELAY_SECONDS,
    ) -> TaskAccepted:
        """
        Queue a power-off. A waiting graceful shutdown is replaced by it.
        :param vm_ref: project-scoped VM identity.

        :param body: the requested operation parameters.
        :param context: actor, request correlation ID, and idempotency key.
        :param delay_seconds: optional delay before the task engine delivers the command.
        :raises InvalidRequestError: if the reason is empty or too long.
        :return: The accepted task, including its replay status.
        """
        return await self._force_power(
            vm_ref, body, context, TaskIntent(CommandKind.FORCE_STOP, delay_seconds=delay_seconds)
        )

    async def force_reboot(self, vm_ref: VmRef, *, body: ForceStopRequest, context: OperationContext) -> TaskAccepted:
        """
        Queue an audited forced power cycle under the force-stop permission.

        :param vm_ref: Project-scoped VM identity.
        :param body: Expected generation and operator reason.
        :param context: Operation audit and idempotency context.
        :return: Accepted durable task.
        """
        return await self._force_power(vm_ref, body, context, TaskIntent(CommandKind.FORCE_REBOOT))

    async def configure(
        self,
        vm_ref: VmRef,
        target: Configuration,
        *,
        expected_generation: int,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Queue a redefinition of a stopped VM with new sizes, hardware, extra NICs and attached disks.
        :param vm_ref: project-scoped VM identity.

        :param target: the target configuration.
        :param expected_generation: the generation the caller saw.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted task, including its replay status.
        """
        digest = fingerprint(vm=vm_ref.vm_id, generation=expected_generation, to=target)
        project = await self._admission.lock_project(vm_ref.project_id)
        vm = await self._admission.lock_vm(vm_ref.project_id, vm_ref.vm_id)

        task_request = TaskRequest(context, "vm.configure", digest)
        replay = await self._admission.replayed(vm_ref.project_id, task_request)
        if replay is not None:
            return TaskAccepted.of(replay, replayed=True)

        require_live(vm)
        require_current(vm, expected_generation)
        node = await self._admission.ready_node(vm.node_id, CommandKind.CONFIGURE, CAPABILITY_CONFIGURE)
        await self.require_stopped(vm)
        await self.require_room(project, vm, node, target)

        layout = await self.disk_layout(vm, include_attached=False)
        attached = await self._layout.resolve_configure_attachments(vm, node, layout, target)
        extra_nics = await self._layout.resolve_extra_nics(vm, target)

        spec = ConfigureSpec(
            vcpus=target.vcpus,
            memory_mib=target.memory_mib,
            hardware=target.hardware,
            storage_pool_uuid=layout.storage_pool_uuid,
            data_disk_count=layout.data_disk_count,
            has_seed=layout.has_seed,
            attached_disks=attached,
            extra_nics=extra_nics,
            iso=await self.iso_source(vm),
            owned_disk_pools=await self.owned_disk_pools(vm),
        )
        vm.vcpus = max(vm.vcpus, target.vcpus)
        vm.memory_bytes = max(vm.memory_bytes, target.memory_mib * MIB)

        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.CONFIGURE, spec))
        self._admission.record(task, task_request)
        return TaskAccepted.of(task, replayed=False)

    async def delete(
        self,
        project_id: UUID,
        vm_id: UUID,
        *,
        body: DeleteRequest,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Queue removal of a stopped VM's definition, keeping or deleting its owned disks.

        :param project_id: the project.
        :param vm_id: the VM.
        :param body: the requested operation parameters.
        :param context: actor, request correlation ID, and idempotency key.
        :raises ConfirmationError: if the typed name does not match.
        :return: The accepted task, including its replay status.
        """
        digest = fingerprint(
            vm=vm_id, generation=body.expected_generation, name=body.confirmation_name, policy=body.disks
        )
        vm = await self._admission.lock_vm(project_id, vm_id)

        task_request = TaskRequest(context, "vm.delete", digest)
        replay = await self._admission.replayed(project_id, task_request)
        if replay is not None:
            return TaskAccepted.of(replay, replayed=True)

        require_live(vm)
        require_current(vm, body.expected_generation)
        require_name(vm, body.confirmation_name)
        node = await self._admission.ready_node(vm.node_id, CommandKind.DELETE, CAPABILITY_DELETE)
        await self.require_stopped(vm)

        layout = await self.disk_layout(vm)
        spec = DeleteSpec(
            policy=body.disks,
            **layout.command_fields(),
            has_iso=vm.iso_image_id is not None,
            owned_disk_pools=await self.owned_disk_pools(vm),
        )
        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.DELETE, spec))
        self._admission.record(task, task_request, {"policy": body.disks.value})
        return TaskAccepted.of(task, replayed=False)

    async def cleanup(
        self,
        project_id: UUID,
        vm_id: UUID,
        *,
        body: CleanupRequest,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Queue permanent removal of the retained disks of a deleted VM.

        :param project_id: the project.
        :param vm_id: the deleted VM.
        :param body: the requested operation parameters.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted task, including its replay status.
        """
        digest = fingerprint(vm=vm_id, generation=body.expected_generation, name=body.confirmation_name)
        vm = await self._admission.lock_vm(project_id, vm_id)

        task_request = TaskRequest(context, "vm.cleanup", digest)
        replay = await self._admission.replayed(project_id, task_request)
        if replay is not None:
            return TaskAccepted.of(replay, replayed=True)

        if vm.deleted_at is None:
            raise NotManagedError(str(vm_id))

        require_current(vm, body.expected_generation)
        require_name(vm, body.confirmation_name)
        node = await self._admission.ready_node(vm.node_id, CommandKind.CLEANUP, CAPABILITY_CLEANUP)

        await self._layout.require_not_fenced(vm)
        layout = await self.disk_layout(vm, only="RETAINED", include_attached=False)
        spec = CleanupSpec(
            storage_pool_uuid=layout.storage_pool_uuid,
            data_disk_count=layout.data_disk_count,
            has_seed=layout.has_seed,
        )

        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.CLEANUP, spec))
        self._admission.record(task, task_request)
        return TaskAccepted.of(task, replayed=False)

    async def require_room(self, project: Project, vm: ManagedVm, node: Node, target: Configuration) -> None:
        """
        Refuse a size the project quota or the node cannot hold.

        :param project: the project, locked.
        :param vm: the VM being resized, locked.
        :param node: its node.
        :param target: the target configuration.
        """
        await self._layout.require_room(project, vm, node, target)

    async def require_stopped(self, vm: ManagedVm) -> None:
        """
        Require the last scan to show the guest stopped.

        :param vm: the VM.
        """
        await self._layout.require_stopped(vm)

    async def disk_layout(self, vm: ManagedVm, only: str | None = None, *, include_attached: bool = True) -> DiskLayout:
        """
        Describe a VM's owned volumes and optionally its attached retained disks.

        :param vm: the VM.
        :param only: describe only owned disks in this state.
        :param include_attached: whether to load active attached retained disk specs.
        :return: A VM's owned volumes and optionally its attached retained disks.
        """
        return await self._layout.disk_layout(vm, only=only, include_attached=include_attached)

    async def owned_disk_pools(self, vm: ManagedVm) -> dict[str, UUID]:
        """
        Map any owned VM volume located on a different pool than the root disk to its pool UUID.

        :param vm: managed VM.
        """
        return await self._layout.owned_disk_pools(vm)

    async def iso_source(self, vm: ManagedVm) -> IsoSource | None:
        """
        Return the wired ``IsoSource`` descriptor for a VM's mounted ISO library entry, if any.

        :param vm: managed VM.
        :return: The wired ``IsoSource`` descriptor for a VM's mounted ISO library entry, if any.
        """
        return await self._layout.iso_source(vm)

    async def _resolve_extra_nics(self, vm: ManagedVm, target: Configuration) -> list[ExtraNicSpec]:
        """
        Reuse existing extra-NIC ports or allocate stable MACs on the primary network.

        :param vm: locked target VM.
        :param target: requested configuration.
        """
        return await self._layout.resolve_extra_nics(vm, target)

    async def _force_power(
        self, vm_ref: VmRef, body: ForceStopRequest, context: OperationContext, intent: TaskIntent
    ) -> TaskAccepted:
        """
        Admit an audited forced stop or reboot using the same authorization and fencing rules.

        :param vm_ref: Project-scoped VM identity.
        :param body: Expected generation and operator reason.
        :param context: Operation audit and idempotency context.
        :param intent: Forced power command.
        :return: Accepted durable task.
        """
        reason = clean_reason(body.reason)
        digest = fingerprint(vm=vm_ref.vm_id, generation=body.expected_generation, why=reason)
        vm = await self._admission.lock_vm(vm_ref.project_id, vm_ref.vm_id)

        task_request = TaskRequest(context, f"vm.{intent.kind.value}", digest)
        replay = await self._admission.replayed(vm_ref.project_id, task_request)
        if replay is not None:
            return TaskAccepted.of(replay, replayed=True)

        require_live(vm)
        require_current(vm, body.expected_generation)
        node = await self._admission.ready_node(vm.node_id, intent.kind, CAPABILITY_FORCE_STOP)
        reboot = intent.kind is CommandKind.FORCE_REBOOT
        if reboot and CAPABILITY_REBOOT not in node.capabilities:
            raise NodeUnavailableError("the agent does not offer reboot")

        await self._supersede_waiting_shutdown(vm)

        task = await self._admission.queue(vm, node, intent)
        vm.desired_power = "running" if reboot else "stopped"
        self._admission.record(task, task_request, {"reason": reason})
        return TaskAccepted.of(task, replayed=False)

    async def _supersede_waiting_shutdown(self, vm: ManagedVm) -> None:
        """
        Replace any active graceful shutdown, which force-stop escalates.

        :param vm: the locked VM.
        """
        waiting = await self._tasks.waiting_shutdown(vm.id)
        if waiting is None:
            return

        waiting.status = TaskStatus.SUPERSEDED.value
        waiting.stage = "superseded"
        waiting.lease_until = None
        waiting.updated_at = self._clock()
