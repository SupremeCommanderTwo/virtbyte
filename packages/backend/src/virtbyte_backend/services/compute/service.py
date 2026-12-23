"""
Guest adoption, power transitions and compute queries.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.compute import fingerprint
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.list_queries import MAX_PAGE_SIZE, ManagedVmQuery
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.task_intent import PowerAction, TaskIntent
from virtbyte_backend.domain.task_request import TaskRequest, VmReservation
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import (
    GuestAlreadyManagedError,
    GuestNotDiscoveredError,
    InvalidGuestError,
    InvalidRequestError,
    ProjectMissingError,
    TaskNotFoundError,
    VmNotAdoptedError,
    VmNotFoundError,
)
from virtbyte_backend.models import DiscoveredVm, ManagedVm
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.ownership import OwnershipRepository
from virtbyte_backend.repositories.projects import ProjectRepository
from virtbyte_backend.repositories.tasks import TaskRepository, new_task
from virtbyte_backend.repositories.vms import ManagedVmRepository, VmView
from virtbyte_backend.schemas.common import node_observation_stale
from virtbyte_backend.schemas.compute import (
    AdoptRequest,
    ComputeEventPage,
    ComputeEventView,
    ManagedVmPage,
    ManagedVmView,
    TaskAccepted,
    TaskPage,
    TaskView,
    UsageView,
)
from virtbyte_backend.schemas.pagination import BackwardPageParams
from virtbyte_backend.services.admission import Admission, require_current
from virtbyte_contracts.agent import CAPABILITY_REBOOT
from virtbyte_contracts.browser_media import CAPABILITY_BROWSER_ISO_BOOT
from virtbyte_contracts.commands import CommandKind

__all__ = ["ComputeService"]


class ComputeService:
    """
    Creates and reads managed VMs, tasks and events; the engine delivers tasks.
    """

    def __init__(self, session: AsyncSession, admission: Admission, policy: FreshnessPolicy, clock: Clock) -> None:
        """
        Create the service.

        :param session: the request's database session; the caller commits it.
        :param admission: the locks, readiness checks and task records every use case shares.
        :param policy: the node freshness thresholds.
        :param clock: the source of the current time.
        """
        self._vms = ManagedVmRepository(session)
        self._tasks = TaskRepository(session)

        self._projects = ProjectRepository(session)
        self._nodes = NodeRepository(session)
        self._ownership = OwnershipRepository(session)

        self._admission = admission
        self._policy = policy
        self._clock = clock

    async def usage(self, project_id: UUID) -> UsageView:
        """
        Return what a project's managed VMs reserve, next to its limits.

        :param project_id: the project.
        :raises ProjectMissingError: if it does not exist.
        :return: What a project's managed VMs reserve, next to its limits.
        """
        project = await self._projects.get(project_id)
        if project is None:
            raise ProjectMissingError(str(project_id))

        used = await self._vms.usage(project_id)
        return UsageView(
            used_vms=used.vms,
            used_vcpus=used.vcpus,
            used_memory_bytes=used.memory_bytes,
            max_vms=project.max_vms,
            max_vcpus=project.max_vcpus,
            max_memory_bytes=project.max_memory_bytes,
        )

    async def adopt(
        self,
        project_id: UUID,
        *,
        body: AdoptRequest,
        context: OperationContext,
        owner_user_id: UUID | None = None,
    ) -> TaskAccepted:
        """
        Take responsibility for a guest a node reported, without changing it.

        :param project_id: the project that will own the VM.
        :param body: the requested operation parameters.
        :param context: actor, request correlation ID, and idempotency key.
        :param owner_user_id: optional creator user UUID recorded as VM owner.
        :raises ProjectMissingError: if the project does not exist.
        :raises IdempotencyConflictError: if the key was used for another request.
        :raises NodeUnavailableError: if the node cannot take commands.
        :raises GuestNotDiscoveredError: if the node did not report the guest.
        :raises InvalidGuestError: if the guest's size is unusable.
        :raises GuestAlreadyManagedError: if another managed VM owns the guest.
        :raises QuotaExceededError: if a project limit would be exceeded.
        :return: The accepted task, including its replay status.
        """
        digest = fingerprint(node=body.node_id, guest=body.libvirt_uuid)
        project = await self._admission.lock_project(project_id)

        task_request = TaskRequest(context, "vm.adopt", digest)
        replay = await self._admission.replayed(project_id, task_request)
        if replay is not None:
            return TaskAccepted.of(replay, replayed=True)

        node = await self._admission.ready_node(body.node_id, CommandKind.CLAIM)
        guest = await self._discovered(node.id, body.libvirt_uuid)
        if await self._vms.is_managed(body.libvirt_uuid):
            raise GuestAlreadyManagedError(str(body.libvirt_uuid))

        await self._admission.require_quota(
            project, VmReservation(guest.vcpus, guest.memory_bytes), owner_user_id=owner_user_id
        )

        vm = ManagedVm(
            project_id=project_id,
            owner_user_id=owner_user_id,
            node_id=node.id,
            libvirt_uuid=body.libvirt_uuid,
            name=guest.name,
            vcpus=guest.vcpus,
            memory_bytes=guest.memory_bytes,
        )
        await self._vms.add(vm)

        task = new_task(vm, node, TaskIntent(CommandKind.CLAIM), self._clock())
        await self._tasks.add(task)
        self._admission.record(task, task_request, {"name": vm.name})
        return TaskAccepted.of(task, replayed=False)

    async def request_action(
        self,
        vm_ref: VmRef,
        action: PowerAction,
        *,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Record the intent to start or gracefully shut down a VM.
        :param vm_ref: project-scoped VM identity.

        :param action: power command, expected generation and delay.
        :param context: actor, request correlation ID, and idempotency key.
        :raises VmNotFoundError: if the VM is not in the project.
        :raises IdempotencyConflictError: if the key was used for another request.
        :raises VmNotAdoptedError: if the guest is not yet bound by its agent.
        :raises GenerationConflictError: if the caller's view is stale.
        :raises VmBusyError: if the VM has an unfinished task.
        :raises NodeUnavailableError: if the node cannot take the command now.
        :return: The accepted task, including its replay status.
        """
        operation = f"vm.{action.kind.value}"
        identity = {"vm": vm_ref.vm_id, "generation": action.expected_generation}
        if action.browser_media_session_id is not None:
            if action.kind is not CommandKind.START:
                raise InvalidRequestError("a browser media session can only be used to start a VM")

            identity["browser_media_session_id"] = action.browser_media_session_id

        digest = fingerprint(**identity)
        vm = await self._admission.lock_vm(vm_ref.project_id, vm_ref.vm_id)

        task_request = TaskRequest(context, operation, digest)
        replay = await self._admission.replayed(vm_ref.project_id, task_request)
        if replay is not None:
            return TaskAccepted.of(replay, replayed=True)

        require_current(vm, action.expected_generation)
        if not vm.adopted:
            raise VmNotAdoptedError(str(vm_ref.vm_id))

        await self._admission.require_idle(vm)

        capability = CAPABILITY_REBOOT if action.kind is CommandKind.REBOOT else None
        if action.browser_media_session_id is not None:
            capability = CAPABILITY_BROWSER_ISO_BOOT

        node = await self._admission.ready_node(vm.node_id, action.kind, capability)
        task = await self._admission.advance_power(
            vm,
            node,
            TaskIntent(
                action.kind,
                delay_seconds=action.delay_seconds,
                browser_media_session_id=action.browser_media_session_id,
            ),
        )
        self._admission.record(task, task_request)
        return TaskAccepted.of(task, replayed=False)

    async def list_vms(
        self,
        project_id: UUID,
        query: ManagedVmQuery,
    ) -> ManagedVmPage:
        """
        Return a page of a project's managed VMs, ordered by id.

        :param project_id: the project.
        :param query: paging and filter criteria.
        :return: A page of a project's managed VMs, ordered by id.
        """
        query = query.capped(MAX_PAGE_SIZE)
        views = await self._vms.views(project_id, query.lookahead())
        owner_names = await self._ownership.owner_display_names([view.vm.owner_user_id for view in views])
        return ManagedVmPage.from_items([self._view(view, owner_names=owner_names) for view in views], query.limit)

    async def get_vm(self, project_id: UUID, vm_id: UUID) -> ManagedVmView:
        """
        Return one managed VM of a project.

        :param project_id: the project.
        :param vm_id: the VM.
        :raises VmNotFoundError: if it is not in the project.
        :return: One managed VM of a project.
        """
        view = await self._vms.view(project_id, vm_id)
        if view is None:
            raise VmNotFoundError(str(vm_id))

        owner_names = await self._ownership.owner_display_names([view.vm.owner_user_id])
        return self._view(view, owner_names=owner_names)

    async def list_tasks(self, project_id: UUID, *, page: BackwardPageParams) -> TaskPage:
        """
        Return a page of a project's tasks, newest first.

        :param project_id: the project.
        :param page: cursor and requested page size.
        :return: A page of a project's tasks, newest first.
        """
        tasks = await self._tasks.page(project_id, before=page.before, limit=page.fetch_limit)
        return TaskPage.from_items([TaskView.of(task) for task in tasks], page.limit)

    async def get_task(self, project_id: UUID, task_id: UUID) -> TaskView:
        """
        Return one task of a project.

        :param project_id: the project.
        :param task_id: the task.
        :raises TaskNotFoundError: if it is not in the project.
        :return: One task of a project.
        """
        task = await self._tasks.get(project_id, task_id)
        if task is None:
            raise TaskNotFoundError(str(task_id))

        return TaskView.of(task)

    async def list_events(self, project_id: UUID, *, page: BackwardPageParams) -> ComputeEventPage:
        """
        Return a page of a project's compute events, newest first.

        :param project_id: the project.
        :param page: cursor and requested page size.
        :return: A page of a project's compute events, newest first.
        """
        events = await self._tasks.events(project_id, before=page.before, limit=page.fetch_limit)
        return ComputeEventPage.from_items([ComputeEventView.of(event) for event in events], page.limit)

    def _view(self, view: VmView, *, owner_names: dict[UUID, str] | None = None) -> ManagedVmView:
        """
        Describe a VM for the API, judging its observation's freshness now.

        :param view: the VM with its node, guest and unfinished task.
        :param owner_names: optional resolved user display names keyed by user UUID.
        :return: A VM for the API, judging its observation's freshness now.
        """
        owner_id = view.vm.owner_user_id
        owner_name = owner_names.get(owner_id) if owner_names and owner_id is not None else None
        return ManagedVmView.of(
            view,
            stale=node_observation_stale(view.node, self._clock(), self._policy),
            owner_display_name=owner_name,
        )

    async def _discovered(self, node_id: UUID, libvirt_uuid: UUID) -> DiscoveredVm:
        """
        Return the guest a node reported.

        :param node_id: the node.
        :param libvirt_uuid: the guest.
        :raises GuestNotDiscoveredError: if the node did not report it.
        :raises InvalidGuestError: if its size is zero.
        :return: The guest a node reported.
        """
        guest = await self._vms.discovered(node_id, libvirt_uuid)
        if guest is None:
            raise GuestNotDiscoveredError(str(libvirt_uuid))

        if guest.vcpus < 1 or guest.memory_bytes < 1:
            raise InvalidGuestError(str(libvirt_uuid))

        return guest
