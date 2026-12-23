"""
The aggregate reads of one metrics scrape, all inside one read-only snapshot transaction.
"""

from collections import Counter
from datetime import datetime

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.compute import ACTIVE_STATUSES, TaskStatus
from virtbyte_backend.models import DiscoveredVm, ImageVersion, ManagedVm, Node, OperationTask, VirtualDisk

__all__ = ["MetricsRepository"]

ACTIVE = tuple(status.value for status in ACTIVE_STATUSES)


class MetricsRepository:
    """
    Counts and sums over nodes, guests, tasks, reservations and images.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: a transaction that has not run a statement yet.
        """
        self._session = session

    async def begin_snapshot(self, statement_timeout_ms: int) -> None:
        """
        Make the transaction a repeatable-read, read-only snapshot with a per-statement time limit.

        Call it first: the isolation level can only be set before the first query.

        :param statement_timeout_ms: the limit of each statement, in milliseconds.
        """
        await self._session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        await self._session.execute(text(f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}"))

    async def nodes(self) -> list[Node]:
        """
        Return every node, revoked ones included.

        :return: Every node, revoked ones included.
        """
        return list((await self._session.scalars(select(Node))).all())

    async def guest_states(self, node_ids: set[object]) -> Counter[str]:
        """
        Count the guests of some nodes by power state.

        :param node_ids: the nodes.
        """
        statement = (
            select(DiscoveredVm.state, func.count())
            .where(DiscoveredVm.node_id.in_(node_ids))
            .group_by(DiscoveredVm.state)
        )
        return Counter({state: count for state, count in (await self._session.execute(statement)).all()})

    async def task_counts(self) -> Counter[tuple[str, str]]:
        """
        Count tasks by kind and status.
        """
        statement = select(OperationTask.kind, OperationTask.status, func.count()).group_by(
            OperationTask.kind, OperationTask.status
        )
        rows = (await self._session.execute(statement)).all()
        return Counter({(kind, status): count for kind, status, count in rows})

    async def held_tasks(self) -> int:
        """
        Count unfinished tasks that wait for an operator.
        """
        statement = select(func.count()).where(
            OperationTask.requires_operator.is_(True), OperationTask.status.in_(ACTIVE)
        )
        return int(await self._session.scalar(statement) or 0)

    async def expired_leases(self, now: datetime) -> int:
        """
        Count running tasks whose delivery lease ran out.

        :param now: the current time.
        """
        statement = select(func.count()).where(
            OperationTask.status == TaskStatus.RUNNING.value, OperationTask.lease_until < now
        )
        return int(await self._session.scalar(statement) or 0)

    async def oldest_queued(self) -> datetime | None:
        """
        Return when the oldest unfinished task that no operator holds was created.

        :return: When the oldest unfinished task that no operator holds was created.
        """
        statement = select(func.min(OperationTask.created_at)).where(
            OperationTask.status.in_(ACTIVE), OperationTask.requires_operator.is_(False)
        )
        return await self._session.scalar(statement)

    async def reserved_compute(self) -> tuple[int, int]:
        """
        Sum the CPUs and memory that live managed VMs reserve.

        :return: the CPUs and the bytes of memory.
        """
        statement = select(
            func.coalesce(func.sum(ManagedVm.vcpus), 0), func.coalesce(func.sum(ManagedVm.memory_bytes), 0)
        ).where(ManagedVm.deleted_at.is_(None))
        vcpus, memory = (await self._session.execute(statement)).one()
        return int(vcpus), int(memory)

    async def reserved_disk(self) -> int:
        """
        Sum the capacity of the disks that are not released.
        """
        statement = select(func.coalesce(func.sum(VirtualDisk.capacity_bytes), 0)).where(
            VirtualDisk.state != "RELEASED"
        )
        return int(await self._session.scalar(statement) or 0)

    async def image_states(self) -> Counter[str]:
        """
        Count image versions by state.
        """
        statement = select(ImageVersion.state, func.count()).group_by(ImageVersion.state)
        return Counter({state: count for state, count in (await self._session.execute(statement)).all()})
