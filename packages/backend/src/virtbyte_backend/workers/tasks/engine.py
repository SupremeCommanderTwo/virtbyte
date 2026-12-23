"""
Durable background task engine loop that claims, dispatches, retries, and settles tasks.
"""

import asyncio
import logging
import random
from collections import Counter
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import Final
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.db import Database
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.compute import LEASE, TaskStatus
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.models import OperationTask
from virtbyte_backend.repositories.tasks import TaskRepository
from virtbyte_backend.services.live_events import LiveEventBus
from virtbyte_backend.services.operations_ha import ClusterHaService
from virtbyte_backend.workers.tasks.artifacts import (
    resolve_image_transfer,
    resolve_iso_transfer,
    upload_artifact,
    with_resolved_pools,
)
from virtbyte_backend.workers.tasks.delivery import (
    CommandSender,
    Delivery,
    DeliveryLease,
    ExistingPool,
    claim_delivery,
    exhaustion_reason,
    hold_task,
    is_exhausted,
)
from virtbyte_backend.workers.tasks.execution import Execution, ExecutionOptions

__all__ = ["TaskEngine", "TaskEngineOptions"]

LOGGER = logging.getLogger(__name__)
BATCH_SIZE: Final[int] = 32


@dataclass(frozen=True, slots=True)
class TaskEngineOptions:
    """
    Clock, delivery concurrency and retry policy of a task engine replica.
    """

    clock: Clock
    interval: float
    concurrency: int
    jitter: Callable[[], float] = lambda: random.uniform(0.5, 1.5)  # noqa: S311
    backend_id: UUID | None = None
    node_concurrency: int = 4
    live_events: LiveEventBus | None = None


class TaskEngine:
    """
    Claims due tasks, sends their commands and records what the agents answer.
    """

    def __init__(
        self, database: Database, agents: CommandSender, options: TaskEngineOptions, *, store: ImageStore | None = None
    ) -> None:
        """
        Create the engine.

        :param database: durable task storage.
        :param agents: agent command transport.
        :param options: delivery and retry options.
        :param store: optional image artifact storage.
        """
        self._database = database
        self._agents = agents
        self._clock = options.clock
        self._execution = Execution(database, ExecutionOptions(options.clock, options.jitter, options.live_events))
        self._backend_id = options.backend_id

        self._interval = options.interval
        self._available = options.concurrency
        self._node_concurrency = options.node_concurrency

        self._node_active: Counter[UUID] = Counter()
        self._claim_lock = asyncio.Lock()
        self._store = store

        self._worker = f"engine-{uuid4()}"
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def set_store(self, store: ImageStore | None) -> None:
        """
        Update the backend image store reference after dynamic runtime configuration.

        :param store: initialized ``ImageStore``, or ``None`` if disabled.
        """
        self._store = store

    def start(self) -> None:
        """
        Begin delivering in the background.
        """
        self._task = asyncio.create_task(self._run(), name="virtbyte-task-engine")

    async def stop(self) -> None:
        """
        Stop delivering; claimed tasks keep their lease and are redelivered.
        """
        if self._task is None:
            return

        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task

        self._task = None

    def wake(self) -> None:
        """
        Look for work now instead of at the next interval.
        """
        self._wake.set()

    async def run_once(self) -> int:
        """
        Deliver due work, refilling slots as individual commands complete.

        :return: Number of tasks dispatched in this round.
        """
        delivered = 0
        active: set[asyncio.Task[None]] = set()
        async with asyncio.TaskGroup() as group:
            # layout-while: Refill the caller's slots until there is no due or active work.
            while True:
                batch = await self._schedule(group)
                active.update(batch)
                delivered += len(batch)
                if not active:
                    break

                _, active = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)

        return delivered

    async def _schedule(self, group: asyncio.TaskGroup) -> list[asyncio.Task[None]]:
        """
        Fill currently available execution slots without waiting for existing deliveries.

        :param group: Owner of the scheduled deliveries.
        :return: Newly scheduled tasks.
        """
        if self._available <= 0 or not await self._holds_leadership():
            return []

        async with self._claim_lock:
            limit = min(self._available, BATCH_SIZE)
            if limit <= 0:
                return []

            batch = await self._claim_due(limit)
            self._available -= len(batch)
            self._node_active.update(delivery.request.node_id for delivery in batch)

        for delivery in batch:
            self._execution.publish(delivery, "delivering", TaskStatus.RUNNING.value)

        if batch and self._available > 0:
            self.wake()

        return [group.create_task(self._deliver_slot(delivery)) for delivery in batch]

    async def _deliver_slot(self, delivery: Delivery) -> None:
        """
        Isolate a delivery failure and immediately release its scheduling capacity.

        :param delivery: Claimed delivery occupying a slot.
        """
        try:
            await self._deliver(delivery)
        except Exception:
            LOGGER.exception("task delivery failed for %s", delivery.task_id)
            try:
                await self._execution.complete(delivery, None, "delivery failed before outcome was confirmed")
            except Exception:
                LOGGER.exception("could not record delivery failure for %s", delivery.task_id)
        finally:
            self._available += 1
            node_id = delivery.request.node_id
            self._node_active[node_id] -= 1
            if not self._node_active[node_id]:
                del self._node_active[node_id]

            self.wake()

    async def _run(self) -> None:
        """
        Dispatch work continuously while individual deliveries proceed independently.
        """
        async with asyncio.TaskGroup() as group:
            # layout-while: Wait for new work, completed deliveries, or the recovery poll.
            while True:
                self._wake.clear()
                try:
                    await self._schedule(group)
                except Exception:
                    LOGGER.exception("task scheduling round failed")

                with suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), self._interval)

    async def _holds_leadership(self) -> bool:
        """
        Acquire or renew the HA leader lease for task delivery when ``backend_id`` is configured.
        """
        if self._backend_id is None:
            return True

        async with self._database.transaction() as session:
            ha = ClusterHaService(session, self._clock, self._backend_id, console_secret=None)
            return await ha.try_acquire_leader("task_engine")

    async def _claim_due(self, limit: int) -> list[Delivery]:
        """
        Claim due tasks, and hold those whose budget or deadline is spent.

        :param limit: number of reserved slots.
        """
        now = self._clock()
        claimed: list[Delivery] = []
        occupied = self._node_active.copy()
        excluded = frozenset(node_id for node_id, count in occupied.items() if count >= self._node_concurrency)
        async with self._database.transaction() as session:
            tasks = TaskRepository(session)
            for task, node in await tasks.due(now, max(limit, BATCH_SIZE), excluded):
                if occupied[node.id] >= self._node_concurrency:
                    continue

                if is_exhausted(task, now):
                    hold_task(tasks, task, now, exhaustion_reason(task))
                    continue

                delivery = claim_delivery(tasks, task, node, DeliveryLease(self._worker, now))
                claimed.append(await self._with_image(session, task, delivery))
                occupied[node.id] += 1
                if len(claimed) == limit:
                    break

        return claimed

    async def _with_image(self, session: AsyncSession, task: OperationTask, delivery: Delivery) -> Delivery:
        """
        Attach image and/or ISO artifacts a provisioning or configure task must upload or clone.

        :param session: the open transaction.
        :param task: the claimed task.
        :param delivery: its delivery.
        """
        image_transfer = await resolve_image_transfer(session, self._store, task, delivery)
        iso_transfer = await resolve_iso_transfer(session, self._store, delivery, target_node_id=task.node_id)
        if image_transfer is None and iso_transfer is None:
            return delivery

        request = with_resolved_pools(delivery.request, image_transfer, iso_transfer)
        return replace(delivery, request=request, image=image_transfer, iso=iso_transfer)

    async def _deliver(self, delivery: Delivery) -> None:
        """
        Send one claimed command and record the outcome.

        :param delivery: the claimed task.
        """
        heartbeat = asyncio.create_task(self._heartbeat(delivery))
        try:
            for transfer in (delivery.image, delivery.iso):
                if transfer is not None and not isinstance(transfer, ExistingPool):
                    if not await self._renew(delivery):
                        return

                    await self._execution.progress(delivery, "transferring-artifact")
                    await upload_artifact(self._agents, delivery.endpoint, delivery.pin, transfer)

            if not await self._renew(delivery):
                return

            response = await self._execution.send_command(self._agents, delivery)
        except AgentError as error:
            await self._execution.complete(delivery, None, str(error))
            return
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat

        await self._execution.complete(delivery, response, None)

    async def _heartbeat(self, delivery: Delivery) -> None:
        """
        Keep an active delivery leased through long transfers and command calls.

        :param delivery: original claim.
        """
        # layout-while: Renew the lease until delivery completes or ownership is lost.
        while True:
            await asyncio.sleep(LEASE.total_seconds() / 3)
            if not await self._renew(delivery):
                return

    async def _renew(self, delivery: Delivery) -> bool:
        """
        Extend only an unexpired claim that still belongs to this worker.

        :param delivery: original claim.
        """
        async with self._database.transaction() as session:
            task = await TaskRepository(session).lock_by_id(delivery.task_id)
            if task is None or task.status != TaskStatus.RUNNING.value:
                return False

            if task.claim_epoch != delivery.claim_epoch or task.worker_id != self._worker:
                return False

            now = self._clock()
            if task.lease_until is None or task.lease_until < now:
                return False

            task.lease_until = now + LEASE
            return True
