"""
Durable tasks: claiming, locking and paging them, their steps, events and idempotency records.
"""

from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.compute import ACTIVE_STATUSES, TaskStatus, command_deadline
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.domain.task_request import TaskAuditEvent, TaskRequest
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import DuplicateError
from virtbyte_backend.models import ComputeEvent, ComputeIdempotency, ManagedVm, Node, OperationTask, TaskStep
from virtbyte_contracts.commands import SPEC_FIELD, CommandKind, CommandRequest

__all__ = ["TaskRepository", "new_task"]

ACTIVE = tuple(status.value for status in ACTIVE_STATUSES)
# Maintenance holds queued starts and provisioning; shutdowns still go.
HELD_IN_MAINTENANCE = (
    CommandKind.START.value,
    CommandKind.PROVISION.value,
    CommandKind.REBOOT.value,
    CommandKind.FORCE_REBOOT.value,
)


class TaskRepository:
    """
    Queries and writes of ``operation_tasks``, ``task_steps``, ``compute_events`` and ``compute_idempotency``.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: the request's or worker's database session.
        """
        self._session = session

    async def due(
        self, now: datetime, limit: int, excluded_nodes: frozenset[UUID] = frozenset()
    ) -> list[tuple[OperationTask, Node]]:
        """
        Lock the tasks due for delivery with their nodes; rows another engine holds are skipped.

        A task is due when it is queued or waiting and its time has come, or running with an
        expired lease. Revoked nodes, held tasks and starts or provisioning on a node in
        maintenance are left alone.

        :param now: the current time.
        :param limit: the batch size.
        :param excluded_nodes: nodes whose execution slots are occupied.
        """
        due = or_(
            and_(
                OperationTask.status.in_((TaskStatus.PENDING.value, TaskStatus.WAITING.value)),
                OperationTask.next_attempt_at <= now,
            ),
            and_(OperationTask.status == TaskStatus.RUNNING.value, OperationTask.lease_until < now),
        )
        statement = (
            select(OperationTask, Node)
            .join(Node, Node.id == OperationTask.node_id)
            .where(Node.revoked.is_(False), OperationTask.requires_operator.is_(False), due)
            .where(~and_(OperationTask.kind.in_(HELD_IN_MAINTENANCE), Node.maintenance.is_(True)))
            .order_by(OperationTask.next_attempt_at, OperationTask.id)
            .limit(limit)
            .with_for_update(skip_locked=True, of=OperationTask)
        )
        if excluded_nodes:
            statement = statement.where(OperationTask.node_id.not_in(excluded_nodes))

        return [(task, node) for task, node in (await self._session.execute(statement)).all()]

    async def get(self, project_id: UUID, task_id: UUID) -> OperationTask | None:
        """
        Return one task of a project, or ``None``.

        :param project_id: the project.
        :param task_id: the task.
        :return: One task of a project, or ``None``.
        """
        statement = select(OperationTask).where(OperationTask.project_id == project_id, OperationTask.id == task_id)
        return await self._session.scalar(statement)

    async def by_id(self, task_id: UUID) -> OperationTask | None:
        """
        Return a task, whatever its project, or ``None``.

        :param task_id: the task.
        :return: A task, whatever its project, or ``None``.
        """
        return await self._session.get(OperationTask, task_id)

    async def lock(self, project_id: UUID, task_id: UUID) -> OperationTask | None:
        """
        Return a project's task and hold its row lock until the transaction ends.

        :param project_id: the project.
        :param task_id: the task.
        :return: A project's task and hold its row lock until the transaction ends.
        """
        statement = select(OperationTask).where(OperationTask.project_id == project_id, OperationTask.id == task_id)
        return await self._session.scalar(statement.with_for_update())

    async def lock_by_id(self, task_id: UUID) -> OperationTask | None:
        """
        Return a task, whatever its project, holding its row lock.

        :param task_id: the task.
        :return: A task, whatever its project, holding its row lock.
        """
        statement = select(OperationTask).where(OperationTask.id == task_id)
        return await self._session.scalar(statement.with_for_update())

    async def page(self, project_id: UUID, *, before: UUID | None, limit: int) -> list[OperationTask]:
        """
        Return a page of a project's tasks, newest first.

        :param project_id: the project.
        :param before: the last id of the previous page.
        :param limit: the page size.
        :return: A page of a project's tasks, newest first.
        """
        statement = select(OperationTask).where(OperationTask.project_id == project_id)
        if before is not None:
            statement = statement.where(OperationTask.id < before)

        statement = statement.order_by(OperationTask.id.desc()).limit(limit)
        return list((await self._session.scalars(statement)).all())

    async def held_page(self, *, before: UUID | None, limit: int) -> list[OperationTask]:
        """
        Return held durable tasks requiring operator intervention across all projects, newest first.

        :param before: cursor task id.
        :param limit: page size.
        :return: Held durable tasks requiring operator intervention across all projects, newest first.
        """
        statement = select(OperationTask).where(
            OperationTask.requires_operator.is_(True), OperationTask.status == TaskStatus.WAITING.value
        )
        if before is not None:
            statement = statement.where(OperationTask.id < before)

        statement = statement.order_by(OperationTask.id.desc()).limit(limit)
        return list((await self._session.scalars(statement)).all())

    async def events(self, project_id: UUID, *, before: UUID | None, limit: int) -> list[ComputeEvent]:
        """
        Return a page of a project's compute events, newest first.

        :param project_id: the project.
        :param before: the last id of the previous page.
        :param limit: the page size.
        :return: A page of a project's compute events, newest first.
        """
        statement = select(ComputeEvent).where(ComputeEvent.project_id == project_id)
        if before is not None:
            statement = statement.where(ComputeEvent.id < before)

        statement = statement.order_by(ComputeEvent.id.desc()).limit(limit)
        return list((await self._session.scalars(statement)).all())

    async def at_generation(self, vm_id: UUID, generation: int) -> OperationTask | None:
        """
        Read the durable task that advanced the VM to a particular generation.

        :param vm_id: Managed VM identity.
        :param generation: Command generation.
        :return: Task for the given VM generation, if any.
        """
        statement = select(OperationTask).where(OperationTask.vm_id == vm_id, OperationTask.generation == generation)
        return await self._session.scalar(statement)

    async def has_active(self, vm_id: UUID) -> bool:
        """
        Tell whether a VM has a pending, running or waiting task.

        :param vm_id: the VM.
        """
        statement = select(OperationTask.id).where(OperationTask.vm_id == vm_id, OperationTask.status.in_(ACTIVE))
        return await self._session.scalar(statement) is not None

    async def has_successor(self, task_id: UUID) -> bool:
        """
        Tell whether a task was already retried.

        :param task_id: the task.
        """
        return await self._session.scalar(select(OperationTask.id).where(OperationTask.retry_of == task_id)) is not None

    async def add(self, task: OperationTask) -> None:
        """
        Insert a task now, so the one-unfinished-task-per-VM constraint answers inside the use case.

        Pending changes are written first: a task superseded in the same transaction must no
        longer count as unfinished when its successor is inserted.

        :param task: the new task.
        :raises DuplicateError: if the VM already has an unfinished task.
        """
        await self._session.flush()
        try:
            self._session.add(task)
            await self._session.flush()
        except IntegrityError as error:
            raise DuplicateError(str(task.vm_id)) from error

    def step(self, task: OperationTask, stage: str) -> None:
        """
        Add a step to a task's history.

        :param task: the task.
        :param stage: what happened.
        """
        self._session.add(TaskStep(task_id=task.id, stage=stage))

    def event(self, task: OperationTask, audit: AuditContext, entry: TaskAuditEvent) -> None:
        """
        Add a compute event about a task.

        :param task: the task concerned.
        :param audit: actor and request correlation ID.
        :param entry: audit action, facts and optional event time.
        """
        event = ComputeEvent(
            project_id=task.project_id,
            vm_id=task.vm_id,
            task_id=task.id,
            actor=audit.actor,
            action=entry.action,
            request_id=audit.request_id,
            details={key: str(value) for key, value in entry.details.items()},
        )
        if entry.recorded_at is not None:
            event.recorded_at = entry.recorded_at

        self._session.add(event)

    async def waiting_shutdown(self, vm_id: UUID) -> OperationTask | None:
        """
        Return a VM's active graceful shutdown that ``force-stop`` may supersede, or ``None``.

        :param vm_id: the VM.
        :return: A VM's active graceful shutdown that ``force-stop`` may supersede, or ``None``.
        """
        statement = select(OperationTask).where(
            OperationTask.vm_id == vm_id,
            OperationTask.kind.in_((CommandKind.SHUTDOWN.value, CommandKind.REBOOT.value)),
            OperationTask.status.in_(ACTIVE),
        )
        return await self._session.scalar(statement)

    def vm_event(self, vm_ref: VmRef, *, audit: AuditContext, action: str, details: dict[str, object]) -> None:
        """
        Add a compute event about a VM that no task carries.
        :param vm_ref: project-scoped VM identity.

        :param audit: actor and request correlation ID.
        :param action: what happened.

        :param details: further facts, stored as text.
        """
        self._session.add(
            ComputeEvent(
                project_id=vm_ref.project_id,
                vm_id=vm_ref.vm_id,
                actor=audit.actor,
                action=action,
                request_id=audit.request_id,
                details={key: str(value) for key, value in details.items()},
            )
        )

    async def idempotency(self, project_id: UUID, request: TaskRequest) -> ComputeIdempotency | None:
        """
        Return the record of an earlier request with this operation key.

        :param project_id: project owning the task.
        :param request: request identity and fingerprint.
        :return: The record of an earlier request with this operation key.
        """
        return await self._session.get(
            ComputeIdempotency, (project_id, request.context.actor, request.operation, request.context.key)
        )

    def remember(self, task: OperationTask, request: TaskRequest) -> None:
        """
        Record which task an idempotency key created.

        :param task: newly created task.
        :param request: operation identity and request fingerprint.
        """
        self._session.add(
            ComputeIdempotency(
                project_id=task.project_id,
                actor=request.context.actor,
                operation=request.operation,
                key=request.context.key,
                request_hash=request.digest,
                task_id=task.id,
            )
        )


def new_task(vm: ManagedVm, node: Node, intent: TaskIntent, now: datetime) -> OperationTask:
    """
    Build a pending task whose command is fixed for all its deliveries.

    :param vm: the VM, with the generation the command carries.
    :param node: the node that will run it.
    :param intent: command kind, payload, and optional delivery delay.
    :param now: the current time.
    :return: A pending task whose command is fixed for all its deliveries.
    """
    run_at = now + timedelta(seconds=intent.delay_seconds) if intent.delay_seconds > 0 else now
    task_deadline = run_at + command_deadline(intent.kind)
    payload_field = SPEC_FIELD.get(intent.kind)
    if payload_field is None and intent.payload is not None:
        raise ValueError("a command without a specification cannot carry a payload")

    command = CommandRequest.model_validate(
        {
            "command_id": uuid4(),
            "kind": intent.kind,
            "node_id": node.id,
            "project_id": vm.project_id,
            "vm_id": vm.id,
            "libvirt_uuid": vm.libvirt_uuid,
            "generation": vm.generation,
            "deadline_unix_ms": int(task_deadline.timestamp() * 1000),
            "browser_media_session_id": intent.browser_media_session_id,
            **({payload_field: intent.payload} if payload_field is not None else {}),
        }
    )
    return OperationTask(
        project_id=vm.project_id,
        vm_id=vm.id,
        node_id=node.id,
        command_id=command.command_id,
        command=command.model_dump(mode="json"),
        kind=intent.kind.value,
        generation=vm.generation,
        status=TaskStatus.PENDING.value,
        next_attempt_at=run_at,
        deadline=task_deadline,
        retry_of=intent.retry_of,
    )
