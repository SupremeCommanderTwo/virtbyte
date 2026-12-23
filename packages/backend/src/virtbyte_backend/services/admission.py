"""
What every task-creating use case needs: locks, node readiness, quotas, idempotency and task records.

Compute, provisioning, management, snapshots and the console all admit a request the same way:
lock the project and the VM, replay an earlier identical request, check the node, queue the task
and record it. They share this class instead of reaching into one another.
"""

from collections.abc import Mapping, Sequence
from typing import Final
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.compute import Quota, Usage, UserResourceUsage, over_quota
from virtbyte_backend.domain.freshness import FreshnessPolicy, NodeFreshness, NodeStatus, status_of
from virtbyte_backend.domain.identity_inputs import OwnerScope
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.domain.task_request import TaskAuditEvent, TaskRequest, VmReservation
from virtbyte_backend.errors import (
    DuplicateError,
    GenerationConflictError,
    IdempotencyConflictError,
    NodeUnavailableError,
    ProjectMissingError,
    QuotaExceededError,
    VmBusyError,
    VmNotFoundError,
)
from virtbyte_backend.models import ManagedVm, Node, OperationTask, Project
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.projects import ProjectRepository
from virtbyte_backend.repositories.tasks import TaskRepository, new_task
from virtbyte_backend.repositories.user_quotas import UserQuotaRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.services.user_quotas import enforce_user_quota
from virtbyte_contracts.agent import CAPABILITY_VM_ACTIONS
from virtbyte_contracts.commands import CommandKind

__all__ = ["Admission", "require_current"]

POWER_FOR_KIND = {CommandKind.START: "running", CommandKind.SHUTDOWN: "stopped", CommandKind.REBOOT: "running"}

DEFAULT_RECORD_STAGE: Final = "queued"


class Admission:
    """
    The steps shared by every use case that queues a task for a VM.
    """

    def __init__(self, session: AsyncSession, policy: FreshnessPolicy, clock: Clock) -> None:
        """
        Create the helpers.

        :param session: the request's database session; the caller commits it.
        :param policy: the node freshness thresholds.
        :param clock: the source of the current time.
        """
        self._vms = ManagedVmRepository(session)
        self._tasks = TaskRepository(session)
        self._projects = ProjectRepository(session)
        self._nodes = NodeRepository(session)
        self._user_quotas = UserQuotaRepository(session)

        self._policy = policy
        self._clock = clock

    async def lock_vm(self, project_id: UUID, vm_id: UUID) -> ManagedVm:
        """
        Lock a project's VM row until the transaction ends.

        :param project_id: the project the VM must belong to.
        :param vm_id: the VM.
        :raises VmNotFoundError: if it is not in the project.
        """
        vm = await self._vms.lock(project_id, vm_id)
        if vm is None:
            raise VmNotFoundError(str(vm_id))

        return vm

    async def ready_node(self, node_id: UUID, kind: CommandKind, capability: str | None = None) -> Node:
        """
        Return the node if it may take a command of this kind now.

        :param node_id: the node.
        :param kind: the command to send.
        :param capability: a further capability the agent must advertise.
        :raises NodeUnavailableError: if it is unknown, revoked, unable, stale or in
            maintenance (for a start).
        :return: The node if it may take a command of this kind now.
        """
        node = await self._nodes.get(node_id)
        if node is None or node.revoked:
            raise NodeUnavailableError("the node is unknown or revoked")

        if CAPABILITY_VM_ACTIONS not in node.capabilities:
            raise NodeUnavailableError("the agent has not enabled guest actions")

        if capability is not None and capability not in node.capabilities:
            raise NodeUnavailableError(f"the agent does not offer {capability}")

        self.require_fresh(node)
        starts_guest = kind in (CommandKind.START, CommandKind.REBOOT, CommandKind.FORCE_REBOOT)
        if starts_guest and node.maintenance:
            raise NodeUnavailableError("the node is in maintenance")

        return node

    async def require_idle(self, vm: ManagedVm) -> None:
        """
        Refuse a new task while another is unfinished.

        :param vm: the locked VM.
        :raises VmBusyError: if a task is pending, running or waiting.
        """
        if await self._tasks.has_active(vm.id):
            raise VmBusyError(str(vm.id))

    async def add_task(self, task: OperationTask) -> None:
        """
        Insert a new task.

        :param task: the task.
        :raises VmBusyError: if the database refuses a second unfinished task for the VM.
        """
        try:
            await self._tasks.add(task)
        except DuplicateError as error:
            raise VmBusyError(str(task.vm_id)) from error

    async def replayed(self, project_id: UUID, request: TaskRequest) -> OperationTask | None:
        """
        Return the task an earlier identical request created, if any.

        :param project_id: project whose lock serializes the operation.
        :param request: operation identity and request fingerprint.
        :raises IdempotencyConflictError: if the key was used for another request.
        :return: The task an earlier identical request created, if any.
        """
        record = await self._tasks.idempotency(project_id, request)
        if record is None:
            return None

        if record.request_hash != request.digest:
            raise IdempotencyConflictError(request.context.key)

        return await self._tasks.by_id(record.task_id)

    def record(
        self,
        task: OperationTask,
        request: TaskRequest,
        details: Mapping[str, object] | None = None,
        *,
        stage: str = DEFAULT_RECORD_STAGE,
    ) -> None:
        """
        Add a task's first step, audit event and idempotency record.

        :param task: newly queued task.
        :param request: operation identity and fingerprint.
        :param details: optional structured audit facts.
        :param stage: initial step stage.
        """
        self._tasks.step(task, stage)
        self._tasks.event(task, request.context, TaskAuditEvent(request.operation, details or {}))
        self._tasks.remember(task, request)

    def record_system(
        self, task: OperationTask, actor: str, operation: str, details: Mapping[str, object] | None = None
    ) -> None:
        """
        Record the first step and audit event for a system-initiated task.

        :param task: newly created system task.
        :param actor: acting system identity.
        :param operation: action label.
        :param details: optional structured audit facts.
        """
        self._tasks.step(task, "queued")
        audit = AuditContext(actor, f"system:{task.id}")
        self._tasks.event(task, audit, TaskAuditEvent(operation, details or {}))

    async def queue(self, vm: ManagedVm, node: Node, intent: TaskIntent) -> OperationTask:
        """
        Advance the VM's generation and add a task for the command, refusing a busy VM.

        :param vm: the VM, locked.
        :param node: its node.
        :param intent: command kind, payload and optional delay.
        :raises VmBusyError: if the VM has another unfinished task.
        """
        await self.require_idle(vm)
        return await self._enqueue(vm, node, intent)

    async def advance_power(self, vm: ManagedVm, node: Node, intent: TaskIntent) -> OperationTask:
        """
        Advance a validated idle or superseded VM's power intent.

        :param vm: locked managed VM.
        :param node: ready target node.
        :param intent: requested start or shutdown, with optional retry lineage.
        """
        vm.desired_power = POWER_FOR_KIND[intent.kind]
        return await self._enqueue(vm, node, intent)

    async def lock_project(self, project_id: UUID) -> Project:
        """
        Lock a project row until the transaction ends; quotas and idempotency keys serialize on it.

        :param project_id: the project.
        :raises ProjectMissingError: if it does not exist.
        """
        project = await self._projects.lock(project_id)
        if project is None:
            raise ProjectMissingError(str(project_id))

        return project

    async def require_quota(
        self,
        project: Project,
        reservation: VmReservation,
        *,
        replacing: ManagedVm | None = None,
        owner_user_id: UUID | None = None,
    ) -> None:
        """
        Refuse a VM, or a new size of one, that would exceed project or user limits.

        :param project: the project, locked.
        :param reservation: requested CPU, memory and disk reservation.
        :param replacing: the VM being resized, whose current reservation is left out.
        :param owner_user_id: optional owner user UUID subject to global/project user quotas.
        :raises QuotaExceededError: naming the limit.
        :raises UserQuotaExceededError: naming the user quota metric exceeded.
        """
        used = await self._vms.usage(project.id)
        if replacing is not None:
            used = Usage(used.vms - 1, used.vcpus - replacing.vcpus, used.memory_bytes - replacing.memory_bytes)

        quota = Quota(project.max_vms, project.max_vcpus, project.max_memory_bytes)
        exceeded = over_quota(quota, used, reservation.vcpus, reservation.memory_bytes)
        if exceeded is not None:
            raise QuotaExceededError(exceeded)

        effective_user = owner_user_id
        if effective_user is None and replacing is not None:
            effective_user = replacing.owner_user_id

        same_owner = replacing is not None and replacing.owner_user_id == effective_user
        reserved_vcpus = 0
        reserved_memory = 0
        if replacing is not None and same_owner:
            reserved_vcpus = replacing.vcpus
            reserved_memory = replacing.memory_bytes

        delta = UserResourceUsage(
            vms=0 if same_owner else 1,
            vcpus=reservation.vcpus - reserved_vcpus,
            memory_bytes=reservation.memory_bytes - reserved_memory,
            disk_bytes=reservation.add_disk_bytes,
        )
        await enforce_user_quota(self._user_quotas, OwnerScope(effective_user, project.id), delta)

    async def require_user_quota(self, user_id: UUID | None, project_id: UUID, delta: UserResourceUsage) -> None:
        """
        Refuse resource growth that would exceed ``user_id``'s global or per-project quota.

        :param user_id: owner user UUID, or ``None``.
        :param project_id: project UUID context.
        :param delta: positive resource increments requested.
        :raises UserQuotaExceededError: naming the exceeded user limit.
        """
        await enforce_user_quota(self._user_quotas, OwnerScope(user_id, project_id), delta)

    async def guest_state(self, vm: ManagedVm) -> str | None:
        """
        Return the power state the last scan observed for a VM's guest, or ``None`` if unobserved.

        :param vm: the VM.
        :return: The power state the last scan observed for a VM's guest, or ``None`` if unobserved.
        """
        return await self._vms.guest_state(vm)

    async def guest_states(self, vms: Sequence[ManagedVm]) -> dict[UUID, str]:
        """
        Return observed guest power states keyed by ``vm.id`` in a single query.

        :param vms: managed VMs whose discovered guest states are requested.
        :return: Observed guest power states keyed by ``vm.id`` in a single query.
        """
        return await self._vms.guest_states(vms)

    def require_fresh(self, node: Node) -> None:
        """
        Refuse a node that is not reporting.

        :param node: the node.
        :raises NodeUnavailableError: unless it is online or degraded.
        """
        state = status_of(
            NodeFreshness(False, node.last_seen_at, bool(node.connection_error or node.host_error)),
            self._clock(),
            self._policy,
        )
        if state not in (NodeStatus.ONLINE, NodeStatus.DEGRADED):
            raise NodeUnavailableError(f"the node is {state.value}")

    async def _enqueue(self, vm: ManagedVm, node: Node, intent: TaskIntent) -> OperationTask:
        """
        Persist a validated command with the next VM generation.

        :param vm: locked VM.
        :param node: ready node.
        :param intent: durable command intent.
        """
        vm.generation += 1
        task = new_task(vm, node, intent, self._clock())
        await self.add_task(task)
        return task


def require_current(vm: ManagedVm, expected_generation: int) -> None:
    """
    Refuse a request made against an old view of the VM.

    :param vm: the locked VM.
    :param expected_generation: the generation the caller saw.
    :raises GenerationConflictError: if it differs.
    """
    if vm.generation != expected_generation:
        raise GenerationConflictError(str(vm.id))
