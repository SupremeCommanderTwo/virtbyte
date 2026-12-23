"""
Monitoring telemetry, threshold alarms, event search, and capacity planning queries.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.operations_ha import DEFAULT_ALARM_EVENT_LIMIT, DEFAULT_METRIC_SAMPLE_LIMIT
from virtbyte_backend.models import (
    AlarmEvent,
    AlarmRule,
    ComputeEvent,
    InfrastructureEvent,
    ManagedVm,
    MetricSample,
    Node,
)
from virtbyte_backend.repositories.filters import contains_text

__all__ = ["MonitoringStore"]


class MonitoringStore:
    """
    Database queries and mutations for metrics, alarm rules/events, event search, and capacity inputs.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Bind a SQLAlchemy session.

        :param session: request-scoped SQLAlchemy session.
        """
        self._session = session

    async def add_metric_sample(self, sample: MetricSample) -> None:
        """
        Persist a metric sample row.

        :param sample: ``MetricSample`` row.
        """
        self._session.add(sample)
        await self._session.flush()

    async def list_metric_samples(
        self,
        target_kind: str,
        target_id: UUID,
        *,
        since: datetime | None = None,
        limit: int = DEFAULT_METRIC_SAMPLE_LIMIT,
    ) -> list[MetricSample]:
        """
        Return metric samples for a node or VM ordered chronologically.

        :param target_kind: ``node`` or ``vm``.
        :param target_id: node or VM UUID.
        :param since: optional lower UTC timestamp bound.
        :param limit: max samples to return.
        :return: Metric samples for a node or VM ordered chronologically.
        """
        stmt = (
            select(MetricSample)
            .where(MetricSample.target_kind == target_kind, MetricSample.target_id == target_id)
            .order_by(MetricSample.sampled_at.desc())
        )
        if since is not None:
            stmt = stmt.where(MetricSample.sampled_at >= since)

        return list(reversed(list(await self._session.scalars(stmt.limit(limit)))))

    async def list_alarm_rules(self, *, project_id: UUID | None = None) -> list[AlarmRule]:
        """
        List alarm rules optionally scoped to a project plus global rules.

        :param project_id: optional project UUID filter.
        :return: The list of alarm rules optionally scoped to a project plus global rules.
        """
        stmt = select(AlarmRule).order_by(AlarmRule.created_at.desc(), AlarmRule.id.desc())
        if project_id is not None:
            stmt = stmt.where(or_(AlarmRule.project_id == project_id, AlarmRule.project_id.is_(None)))

        return list(await self._session.scalars(stmt))

    async def get_alarm_rule(self, rule_id: UUID) -> AlarmRule | None:
        """
        Fetch an alarm rule by primary key.

        :param rule_id: rule UUID.
        :return: An alarm rule by primary key.
        """
        return await self._session.get(AlarmRule, rule_id)

    async def add_alarm_rule(self, rule: AlarmRule) -> None:
        """
        Insert a new alarm rule row.

        :param rule: ``AlarmRule`` row.
        """
        self._session.add(rule)
        await self._session.flush()

    async def delete_alarm_rule(self, rule: AlarmRule) -> None:
        """
        Remove an alarm rule row.

        :param rule: rule to delete.
        """
        await self._session.delete(rule)

    async def add_alarm_event(self, event: AlarmEvent) -> None:
        """
        Persist an alarm event row.

        :param event: ``AlarmEvent`` row.
        """
        self._session.add(event)
        await self._session.flush()

    async def list_alarm_events(
        self, *, rule_id: UUID | None = None, limit: int = DEFAULT_ALARM_EVENT_LIMIT
    ) -> list[AlarmEvent]:
        """
        List recent alarm events, newest first.

        :param rule_id: optional rule UUID filter.
        :param limit: max rows to return.
        :return: The list of recent alarm events, newest first.
        """
        stmt = select(AlarmEvent).order_by(AlarmEvent.triggered_at.desc(), AlarmEvent.id.desc())
        if rule_id is not None:
            stmt = stmt.where(AlarmEvent.rule_id == rule_id)

        return list(await self._session.scalars(stmt.limit(limit)))

    async def has_recent_alarm_event(
        self, rule_id: UUID, target_kind: str, target_id: UUID, *, since: datetime
    ) -> bool:
        """
        Return whether ``rule_id`` already triggered for ``target_id`` at or after ``since``.

        :param rule_id: alarm rule UUID.
        :param target_kind: ``node`` or ``vm``.
        :param target_id: node or VM UUID.
        :param since: lower UTC timestamp cutoff.
        :return: Whether ``rule_id`` already triggered for ``target_id`` at or after ``since``.
        """
        stmt = (
            select(AlarmEvent.id)
            .where(
                AlarmEvent.rule_id == rule_id,
                AlarmEvent.target_kind == target_kind,
                AlarmEvent.target_id == target_id,
                AlarmEvent.triggered_at >= since,
            )
            .limit(1)
        )
        return await self._session.scalar(stmt) is not None

    async def search_compute_events(
        self, *, query: str | None, project_id: UUID | None, limit: int
    ) -> list[ComputeEvent]:
        """
        Search compute audit events by text substring in action, actor or request id.

        :param query: literal substring search query.
        :param project_id: optional project filter.
        :param limit: max rows.
        """
        stmt = select(ComputeEvent).order_by(ComputeEvent.recorded_at.desc()).limit(limit)

        if project_id is not None:
            stmt = stmt.where(ComputeEvent.project_id == project_id)

        if query:
            stmt = stmt.where(contains_text(query, ComputeEvent.action, ComputeEvent.actor, ComputeEvent.request_id))

        return list(await self._session.scalars(stmt))

    async def search_infra_events(self, *, query: str | None, limit: int) -> list[InfrastructureEvent]:
        """
        Search infrastructure/hypervisor events by kind or entity UUID.

        :param query: literal substring search query.
        :param limit: max rows.
        """
        stmt = select(InfrastructureEvent).order_by(InfrastructureEvent.recorded_at.desc()).limit(limit)

        if query:
            stmt = stmt.where(contains_text(query, InfrastructureEvent.kind, InfrastructureEvent.node_id))

        return list(await self._session.scalars(stmt))

    async def cluster_capacity_inputs(self) -> tuple[int, int, int, int, list[Node]]:
        """
        Gather cluster CPU/memory totals from active nodes and reservations from live VMs.
        """
        nodes = list(await self._session.scalars(select(Node).where(Node.revoked.is_(False))))
        vm_stmt = select(
            func.coalesce(func.sum(ManagedVm.vcpus), 0),
            func.coalesce(func.sum(ManagedVm.memory_bytes), 0),
        ).where(ManagedVm.deleted_at.is_(None))
        vm_row = (await self._session.execute(vm_stmt)).one()

        total_cpus = 0
        total_mem = 0
        for node in nodes:
            host = node.host or {}
            total_cpus += int(host.get("logical_cpus", 0))
            total_mem += int(host.get("memory_total_bytes", 0))

        return total_cpus, int(vm_row[0] or 0), total_mem, int(vm_row[1] or 0), nodes

    async def latest_node_metrics(self, node_ids: list[UUID]) -> list[MetricSample]:
        """
        Return recent metric samples recorded for ``node_ids``.

        :param node_ids: node UUIDs.
        :return: Recent metric samples recorded for ``node_ids``.
        """
        if not node_ids:
            return []

        stmt = (
            select(MetricSample)
            .where(MetricSample.target_kind == "node", MetricSample.target_id.in_(node_ids))
            .order_by(MetricSample.sampled_at.desc())
            .limit(len(node_ids) * 5)
        )
        return list(await self._session.scalars(stmt))
