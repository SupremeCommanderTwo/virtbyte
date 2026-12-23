"""
Operator recovery workflow for held compute tasks and shared task-advancement helpers.
"""

from typing import Final
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.compute import TaskStatus, fingerprint
from virtbyte_backend.domain.operation_context import AuditContext, OperationContext
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.domain.task_request import TaskAuditEvent, TaskRef, TaskRequest
from virtbyte_backend.errors import InvalidRequestError, NotAuthorizedError, TaskNotFoundError, TaskNotHeldError
from virtbyte_backend.models import OperationTask
from virtbyte_backend.repositories.tasks import TaskRepository
from virtbyte_backend.repositories.users import UserRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.compute import RetryRequest, TaskAccepted, TaskPage, TaskView
from virtbyte_backend.schemas.pagination import BackwardPageParams
from virtbyte_backend.services.admission import Admission, require_current
from virtbyte_contracts.commands import CommandKind

__all__ = ["OperatorTaskCoordinator"]

MAX_REASON_LENGTH: Final[int] = 512
RETRYABLE_KINDS = (CommandKind.START.value, CommandKind.SHUTDOWN.value)


class OperatorTaskCoordinator:
    """
    Handles listing, retrying, and retiring held compute tasks requiring operator intervention.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        clock: Clock,
    ) -> None:
        """
        Bind compute repositories and admission helpers.

        :param session: caller's transaction.
        :param admission: shared locking and readiness checks.
        :param clock: source of current UTC timestamps.
        """
        self._vms = ManagedVmRepository(session)
        self._tasks = TaskRepository(session)
        self._users = UserRepository(session)
        self._admission = admission
        self._clock = clock

    async def list_held_tasks(self, *, page: BackwardPageParams) -> TaskPage:
        """
        Return held durable tasks requiring operator review across all projects, newest first.

        :param page: cursor and requested page size.
        :return: Held durable tasks requiring operator review across all projects, newest first.
        """
        tasks = await self._tasks.held_page(before=page.before, limit=page.fetch_limit)
        return TaskPage.from_items([TaskView.of(task) for task in tasks], page.limit)

    async def retry_held_task(
        self,
        task_ref: TaskRef,
        *,
        body: RetryRequest,
        context: OperationContext,
        actor_user_id: UUID | None,
    ) -> TaskAccepted:
        """
        Replace a held start or shutdown with a successor that repeats its intent.

        :param task_ref: project-scoped held task identity.
        :param body: the requested operation parameters.
        :param context: actor, request correlation ID, and idempotency key.
        :param actor_user_id: the user acting, re-checked under lock; ``None`` for local operator.
        :raises TaskNotFoundError: if the task is not in the project.
        :raises NotAuthorizedError: if the user lost platform authority.
        :raises InvalidRequestError: if the reason is empty or too long.
        :raises IdempotencyConflictError: if the key was used for another request.
        :raises TaskNotHeldError: if the task cannot be retried.
        :raises GenerationConflictError: if the VM changed since the caller looked.
        :raises NodeUnavailableError: if the node cannot take the command now.
        :return: The accepted task, including its replay status.
        """
        project_id, task_id = task_ref.project_id, task_ref.task_id
        reason = _retry_reason(body.reason)
        digest = fingerprint(task=task_id, generation=body.expected_generation, why=reason)
        await self._require_platform_admin(actor_user_id)

        task = await self._lock_task(project_id, task_id)
        vm = await self._admission.lock_vm(project_id, task.vm_id)

        task_request = TaskRequest(context, "task.retry", digest)
        replay = await self._admission.replayed(project_id, task_request)
        if replay is not None:
            return TaskAccepted.of(replay, replayed=True)

        await self._require_retryable(task)
        if task.command.get("browser_media_session_id") is not None:
            raise InvalidRequestError(
                "The browser ISO session cannot be retried. Reconcile the VM and select the ISO again."
            )

        require_current(vm, body.expected_generation)
        node = await self._admission.ready_node(vm.node_id, CommandKind(task.kind))

        task.status = TaskStatus.SUPERSEDED.value
        task.updated_at = self._clock()
        successor = await self._admission.advance_power(vm, node, TaskIntent(CommandKind(task.kind), retry_of=task.id))
        successor.recovery_reason = reason

        self._admission.record(successor, task_request, {"superseded": task.id})
        return TaskAccepted.of(successor, replayed=False)

    async def operator_retry_task(
        self,
        task_id: UUID,
        *,
        reason: str,
        context: OperationContext,
        actor_user_id: UUID | None,
    ) -> TaskAccepted:
        """
        Retry a held start/shutdown task identified only by ``task_id`` across projects.

        :param task_id: held task id.
        :param reason: operator rationale.
        :param context: actor, request correlation ID, and idempotency key.
        :param actor_user_id: acting user id, or ``None`` for CLI/local operator.
        :raises TaskNotFoundError: if the task does not exist.
        :return: The accepted task, including its replay status.
        """
        task = await self._tasks.by_id(task_id)
        if task is None:
            raise TaskNotFoundError(str(task_id))

        vm = await self._vms.get(task.vm_id)
        if vm is None:
            raise TaskNotFoundError(str(task_id))

        return await self.retry_held_task(
            TaskRef(task.project_id, task_id),
            body=RetryRequest.model_construct(expected_generation=vm.generation, reason=reason),
            context=context,
            actor_user_id=actor_user_id,
        )

    async def fail_held_task(
        self,
        task_id: UUID,
        *,
        reason: str,
        audit: AuditContext,
        actor_user_id: UUID | None,
    ) -> TaskView:
        """
        Explicitly retire a held task as ``FAILED`` so the VM is unblocked for new operations.

        :param task_id: held task id.
        :param reason: operator explanation.
        :param audit: actor and request correlation ID.
        :param actor_user_id: acting user id, or ``None`` for local/CLI operator.

        :raises TaskNotFoundError: if no such task exists.
        :raises TaskNotHeldError: if the task is not currently held.
        """
        clean = _retry_reason(reason)
        await self._require_platform_admin(actor_user_id)
        task = await self._tasks.lock_by_id(task_id)
        if task is None:
            raise TaskNotFoundError(str(task_id))

        not_held = task.status != TaskStatus.WAITING.value or not task.requires_operator
        if not_held:
            raise TaskNotHeldError(str(task_id))

        task.status = TaskStatus.FAILED.value
        task.requires_operator = False
        task.recovery_reason = clean
        task.last_error = f"operator retired: {clean}"[:256]
        task.updated_at = self._clock()

        self._tasks.step(task, "operator_failed")
        self._tasks.event(task, audit, TaskAuditEvent("task.fail", {"reason": clean}))
        return TaskView.of(task)

    async def _lock_task(self, project_id: UUID, task_id: UUID) -> OperationTask:
        """
        Lock a project's task row until the transaction ends.

        :param project_id: the project the task must belong to.
        :param task_id: the task.
        :raises TaskNotFoundError: if it is not in the project.
        """
        task = await self._tasks.lock(project_id, task_id)
        if task is None:
            raise TaskNotFoundError(str(task_id))

        return task

    async def _require_retryable(self, task: OperationTask) -> None:
        """
        Refuse a retry of anything but a held start or shutdown without a successor.

        :param task: the locked task.
        :raises TaskNotHeldError: if it cannot be retried.
        """
        is_waiting_operator = task.status == TaskStatus.WAITING.value and task.requires_operator
        held = is_waiting_operator and task.kind in RETRYABLE_KINDS
        if not held or await self._tasks.has_successor(task.id):
            raise TaskNotHeldError(str(task.id))

    async def _require_platform_admin(self, user_id: UUID | None) -> None:
        """
        Re-check, inside the transaction, that the acting user is still an admin.

        :param user_id: the user, or ``None`` for the local operator.
        :raises NotAuthorizedError: if the user is gone, disabled or demoted.
        """
        if user_id is None:
            return

        user = await self._users.lock_shared(user_id)
        not_admin = user is None or user.disabled or not user.platform_admin
        if not_admin:
            raise NotAuthorizedError(str(user_id))


def _retry_reason(reason: str) -> str:
    """
    Return the trimmed reason for a retry.

    :param reason: the administrator's text.
    :raises InvalidRequestError: if it is not 1 to 512 characters.
    :return: The trimmed reason for a retry.
    """
    trimmed = reason.strip()
    if not 1 <= len(trimmed) <= MAX_REASON_LENGTH:
        raise InvalidRequestError("the reason must be 1 to 512 characters")

    return trimmed
