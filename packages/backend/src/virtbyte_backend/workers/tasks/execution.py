"""
Deliver, observe and settle an agent command under its durable task lease.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.db import Database
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.compute import MAX_ATTEMPTS, WAIT_STAGES, TaskStatus, backoff
from virtbyte_backend.domain.task_request import TaskAuditEvent
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.agent.base import AgentAddress
from virtbyte_backend.models import OperationTask
from virtbyte_backend.repositories.tasks import TaskRepository
from virtbyte_backend.schemas.live_events import LiveEventNotice
from virtbyte_backend.services.live_events import LiveEventBus
from virtbyte_backend.services.settlement import SETTLED_ON_FAILURE, Settlement
from virtbyte_backend.services.settlement.context import SettlementOutcome
from virtbyte_backend.workers.tasks.delivery import (
    MAX_ERROR_LENGTH,
    AsyncCommandSender,
    CommandSender,
    Delivery,
    hold_task,
    invalid_answer,
    record_task_event,
)
from virtbyte_contracts.commands import CommandKind, CommandOutcome, CommandResponse

__all__ = ["Execution", "ExecutionOptions"]


@dataclass(frozen=True, slots=True)
class ExecutionOptions:
    """
    Timing and notification dependencies for a task execution.
    """

    clock: Clock
    jitter: Callable[[], float]
    live_events: LiveEventBus | None


@dataclass(frozen=True, slots=True)
class RetryReason:
    """
    Retry diagnostics and the execution stage reported by the agent.
    """

    message: str
    stage: str = "waiting"


class Execution:
    """
    Execute an accepted agent command and apply its durable outcome.
    """

    def __init__(self, database: Database, options: ExecutionOptions) -> None:
        """
        Bind execution transport, persistence and notifications.

        :param database: Durable task database.
        :param options: Timing and live notification dependencies.
        """
        self._database = database
        self._clock = options.clock
        self._jitter = options.jitter
        self._live_events = options.live_events

    async def send_command(self, agents: CommandSender, delivery: Delivery) -> CommandResponse:
        """
        Use the asynchronous execution protocol when advertised by the agent.

        :param agents: Current agent command transport.
        :param delivery: Durable command and pinned agent identity.
        :return: Final attempt outcome.
        :raises AgentError: If execution cannot be confirmed.
        """
        if not delivery.async_commands or not isinstance(agents, AsyncCommandSender):
            return await agents.command(delivery.endpoint, pin=delivery.pin, request=delivery.request)

        address = AgentAddress(delivery.endpoint, delivery.pin)
        remaining = max(0.0, delivery.request.deadline_unix_ms / 1000 - self._clock().timestamp())
        try:
            async with asyncio.timeout(remaining):
                return await self._watch_execution(agents, delivery, address)
        except TimeoutError as error:
            raise AgentError("command deadline passed before outcome was confirmed") from error

    async def progress(self, delivery: Delivery, stage: str) -> None:
        """
        Record meaningful progress for the current lease and notify browsers after commit.

        :param delivery: Original command delivery.
        :param stage: Agent execution or artifact transfer stage.
        """
        async with self._database.transaction() as session:
            tasks = TaskRepository(session)
            task = await tasks.lock_by_id(delivery.task_id)
            if task is None or task.status != TaskStatus.RUNNING.value:
                return

            if task.claim_epoch != delivery.claim_epoch:
                return

            if task.stage == stage:
                return

            task.stage = stage
            task.updated_at = self._clock()
            tasks.step(task, stage)

        self.publish(delivery, stage, TaskStatus.RUNNING.value)

    def publish(self, delivery: Delivery, stage: str, status: str) -> None:
        """
        Notify subscribers of a committed task transition in the owning project.

        :param delivery: Task identity and scope.
        :param stage: Committed stage.
        :param status: Committed task status.
        """
        if self._live_events is None:
            return

        request = delivery.request
        self._live_events.publish(
            LiveEventNotice(
                seq=0,
                occurred_at_unix_ms=int(self._clock().timestamp() * 1000),
                source="task",
                kind=f"task.{status.lower()}",
                lifecycle=stage,
                node_id=request.node_id,
                cluster_id=delivery.cluster_id,
                project_id=request.project_id,
                vm_id=request.vm_id,
                task_id=delivery.task_id,
            )
        )

    async def complete(self, delivery: Delivery, response: CommandResponse | None, failure: str | None) -> None:
        """
        Record what happened, unless a newer claim or a final state superseded it.

        :param delivery: the claimed task.
        :param response: the agent's answer, if it gave one.
        :param failure: why there is none.
        """
        now = self._clock()
        async with self._database.transaction() as session:
            tasks = TaskRepository(session)
            task = await tasks.lock_by_id(delivery.task_id)
            if task is None or task.status != TaskStatus.RUNNING.value:
                return

            if task.claim_epoch != delivery.claim_epoch:
                return

            problem = failure or invalid_answer(task, response)
            if problem is not None or response is None:
                self._retry_later(tasks, task, now, RetryReason(problem or "no answer"))
            else:
                await self._apply(session, task, response, now)

            stage, status = task.stage, task.status

        self.publish(delivery, stage, status)

    async def _watch_execution(
        self, agents: AsyncCommandSender, delivery: Delivery, address: AgentAddress
    ) -> CommandResponse:
        """
        Monitor the accepted command under its original durable delivery lease.

        :param agents: Asynchronous agent transport.
        :param delivery: Original command delivery.
        :param address: Pinned agent address.
        :return: Completed command attempt.
        :raises AgentError: If the agent returns a different command identity.
        """
        execution = await agents.submit_command(address, delivery.request)
        previous = None
        # layout-while: Await bounded long polls until the accepted command completes.
        while execution.command_id == delivery.request.command_id:
            if execution.response is not None:
                return execution.response

            if execution.state != previous:
                await self.progress(delivery, f"agent-{execution.state}")
                previous = execution.state

            execution = await agents.command_status(address, delivery.request.command_id)

        raise AgentError("agent returned a different command execution identity")

    async def _apply(
        self,
        session: AsyncSession,
        task: OperationTask,
        response: CommandResponse,
        now: datetime,
    ) -> None:
        """
        Apply a valid answer to the task and settle what it means.

        :param session: transaction holding the task row lock.
        :param task: the task answered.
        :param response: the agent's valid answer.
        :param now: the current time.
        """
        tasks = TaskRepository(session)
        if response.outcome is CommandOutcome.RETRYABLE:
            self._retry_later(tasks, task, now, RetryReason(response.message or response.stage, response.stage))
            return

        succeeded = response.outcome is CommandOutcome.SUCCEEDED
        task.status = (TaskStatus.SUCCEEDED if succeeded else TaskStatus.FAILED).value
        task.stage = response.stage
        task.last_error = None if succeeded else response.message

        task.observed_state = response.observed_state and response.observed_state.value
        task.lease_until = None
        task.updated_at = now

        tasks.step(task, response.stage)
        record_task_event(
            tasks,
            task,
            f"agent:{task.node_id}",
            TaskAuditEvent(f"task.{task.status.lower()}", {"stage": response.stage}, now),
        )
        if succeeded or CommandKind(task.kind) in SETTLED_ON_FAILURE:
            await Settlement(session).settle(task, SettlementOutcome(succeeded, now, response))

    def _retry_later(self, tasks: TaskRepository, task: OperationTask, now: datetime, reason: RetryReason) -> None:
        """
        Schedule another delivery of the same command, or hold the task.

        :param tasks: the task repository of the open transaction.
        :param task: the task that did not finish.
        :param now: the current time.
        :param reason: why it did not.
        """
        message = reason.message[:MAX_ERROR_LENGTH]
        stage = reason.stage

        task.last_error = message
        task.lease_until = None
        task.updated_at = now

        waiting = stage in WAIT_STAGES
        if now >= task.deadline:
            hold_task(tasks, task, now, f"command deadline passed: {message}")
            return

        if task.attempts >= MAX_ATTEMPTS and not waiting:
            hold_task(tasks, task, now, f"retry budget exhausted: {message}")
            return

        task.status = TaskStatus.WAITING.value
        task.stage = stage if waiting else "waiting"
        delay = timedelta(seconds=self._jitter()) if waiting else backoff(task.attempts, self._jitter())
        task.next_attempt_at = min(now + delay, task.deadline)
        tasks.step(task, f"retry: {message}"[:MAX_ERROR_LENGTH])
