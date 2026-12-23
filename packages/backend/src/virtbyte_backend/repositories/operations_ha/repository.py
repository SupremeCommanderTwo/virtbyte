"""
Facade repository combining monitoring, automation, API token, and HA queries.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.operations_ha import (
    DEFAULT_ALARM_EVENT_LIMIT,
    DEFAULT_METRIC_SAMPLE_LIMIT,
    DEFAULT_REPLICA_VERSION,
    DEFAULT_SCHEDULED_TASK_LIMIT,
)
from virtbyte_backend.models import (
    AlarmEvent,
    AlarmRule,
    ApiToken,
    BackendReplica,
    ComputeEvent,
    HaLease,
    InfrastructureEvent,
    MetricSample,
    Node,
    ResourceProfile,
    ScheduledTask,
)
from virtbyte_backend.repositories.operations_ha.automation_ha import AutomationHaStore
from virtbyte_backend.repositories.operations_ha.monitoring import MonitoringStore

__all__ = ["OperationsHaRepository"]


class OperationsHaRepository:
    """
    Persistence queries and writes for monitoring, automation and control-plane HA tables.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: request-scoped SQLAlchemy session.
        """
        self._session = session
        self._monitoring = MonitoringStore(session)
        self._automation_ha = AutomationHaStore(session)

    async def add_metric_sample(self, sample: MetricSample) -> None:
        """
        Persist a metric sample row.

        :param sample: ``MetricSample`` row.
        """
        await self._monitoring.add_metric_sample(sample)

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
        return await self._monitoring.list_metric_samples(target_kind, target_id, since=since, limit=limit)

    async def list_alarm_rules(self, *, project_id: UUID | None = None) -> list[AlarmRule]:
        """
        List alarm rules optionally scoped to a project plus global rules.

        :param project_id: optional project UUID filter.
        :return: The list of alarm rules optionally scoped to a project plus global rules.
        """
        return await self._monitoring.list_alarm_rules(project_id=project_id)

    async def get_alarm_rule(self, rule_id: UUID) -> AlarmRule | None:
        """
        Fetch an alarm rule by primary key.

        :param rule_id: rule UUID.
        :return: An alarm rule by primary key.
        """
        return await self._monitoring.get_alarm_rule(rule_id)

    async def add_alarm_rule(self, rule: AlarmRule) -> None:
        """
        Insert a new alarm rule row.

        :param rule: ``AlarmRule`` row.
        """
        await self._monitoring.add_alarm_rule(rule)

    async def delete_alarm_rule(self, rule: AlarmRule) -> None:
        """
        Remove an alarm rule row.

        :param rule: rule to delete.
        """
        await self._monitoring.delete_alarm_rule(rule)

    async def has_recent_alarm_event(
        self, rule_id: UUID, target_kind: str, target_id: UUID, *, since: datetime
    ) -> bool:
        """
        Return whether ``rule_id`` already fired for ``target_id`` since ``since``.

        :param rule_id: alarm rule UUID.
        :param target_kind: ``node`` or ``vm``.
        :param target_id: target node or VM UUID.
        :param since: lower UTC timestamp cutoff.
        :return: Whether ``rule_id`` already fired for ``target_id`` since ``since``.
        """
        return await self._monitoring.has_recent_alarm_event(rule_id, target_kind, target_id, since=since)

    async def add_alarm_event(self, event: AlarmEvent) -> None:
        """
        Persist an alarm event row.

        :param event: ``AlarmEvent`` row.
        """
        await self._monitoring.add_alarm_event(event)

    async def list_alarm_events(
        self, *, rule_id: UUID | None = None, limit: int = DEFAULT_ALARM_EVENT_LIMIT
    ) -> list[AlarmEvent]:
        """
        List recent alarm events, newest first.

        :param rule_id: optional rule UUID filter.
        :param limit: max rows to return.
        :return: The list of recent alarm events, newest first.
        """
        return await self._monitoring.list_alarm_events(rule_id=rule_id, limit=limit)

    async def search_compute_events(
        self, *, query: str | None, project_id: UUID | None, limit: int
    ) -> list[ComputeEvent]:
        """
        Search compute audit events by text substring in action, actor or request id.

        :param query: literal substring search query.
        :param project_id: optional project filter.
        :param limit: max rows.
        """
        return await self._monitoring.search_compute_events(query=query, project_id=project_id, limit=limit)

    async def search_infra_events(self, *, query: str | None, limit: int) -> list[InfrastructureEvent]:
        """
        Search infrastructure/hypervisor events by kind or entity UUID.

        :param query: literal substring search query.
        :param limit: max rows.
        """
        return await self._monitoring.search_infra_events(query=query, limit=limit)

    async def cluster_capacity_inputs(self) -> tuple[int, int, int, int, list[Node]]:
        """
        Gather cluster CPU/memory totals from active nodes and reservations from live VMs.
        """
        return await self._monitoring.cluster_capacity_inputs()

    async def latest_node_metrics(self, node_ids: list[UUID]) -> list[MetricSample]:
        """
        Return recent metric samples recorded for ``node_ids``.

        :param node_ids: node UUIDs.
        :return: Recent metric samples recorded for ``node_ids``.
        """
        return await self._monitoring.latest_node_metrics(node_ids)

    async def list_scheduled_tasks(self, project_id: UUID) -> list[ScheduledTask]:
        """
        List scheduled automation tasks belonging to ``project_id``.

        :param project_id: project UUID.
        :return: The list of scheduled automation tasks belonging to ``project_id``.
        """
        return await self._automation_ha.list_scheduled_tasks(project_id)

    async def due_scheduled_tasks(
        self, now: datetime, *, limit: int = DEFAULT_SCHEDULED_TASK_LIMIT
    ) -> list[ScheduledTask]:
        """
        Lock enabled scheduled tasks whose ``next_run_at <= now``.

        :param now: current UTC timestamp.
        :param limit: max batch size.
        """
        return await self._automation_ha.due_scheduled_tasks(now, limit=limit)

    async def get_scheduled_task(self, project_id: UUID, schedule_id: UUID) -> ScheduledTask | None:
        """
        Fetch one scheduled automation task inside a project.

        :param project_id: project UUID.
        :param schedule_id: schedule UUID.
        :return: One scheduled automation task inside a project.
        """
        return await self._automation_ha.get_scheduled_task(project_id, schedule_id)

    async def add_scheduled_task(self, task: ScheduledTask) -> None:
        """
        Insert a scheduled automation task.

        :param task: ``ScheduledTask`` row.
        """
        await self._automation_ha.add_scheduled_task(task)

    async def delete_scheduled_task(self, task: ScheduledTask) -> None:
        """
        Delete a scheduled automation task.

        :param task: row to delete.
        """
        await self._automation_ha.delete_scheduled_task(task)

    async def list_profiles(self, *, kind: str | None = None) -> list[ResourceProfile]:
        """
        List VM or host profiles ordered by name.

        :param kind: optional ``vm`` or ``host`` filter.
        :return: The list of vM or host profiles ordered by name.
        """
        return await self._automation_ha.list_profiles(kind=kind)

    async def get_profile(self, profile_id: UUID) -> ResourceProfile | None:
        """
        Fetch one resource profile by primary key.

        :param profile_id: profile UUID.
        :return: One resource profile by primary key.
        """
        return await self._automation_ha.get_profile(profile_id)

    async def add_profile(self, profile: ResourceProfile) -> None:
        """
        Insert a new resource profile.

        :param profile: ``ResourceProfile`` row.
        """
        await self._automation_ha.add_profile(profile)

    async def delete_profile(self, profile: ResourceProfile) -> None:
        """
        Delete a resource profile.

        :param profile: row to delete.
        """
        await self._automation_ha.delete_profile(profile)

    async def list_api_tokens(self) -> list[ApiToken]:
        """
        List all API tokens ordered by creation date, newest first.

        :return: All API tokens ordered by creation date, newest first.
        """
        return await self._automation_ha.list_api_tokens()

    async def get_api_token(self, token_id: UUID) -> ApiToken | None:
        """
        Fetch an API token by primary key.

        :param token_id: token UUID.
        :return: An API token by primary key.
        """
        return await self._automation_ha.get_api_token(token_id)

    async def get_api_token_by_hash(self, token_hash: bytes) -> ApiToken | None:
        """
        Look up an API token by SHA-256 hash.

        :param token_hash: 32-byte SHA-256 digest.
        """
        return await self._automation_ha.get_api_token_by_hash(token_hash)

    async def add_api_token(self, token: ApiToken) -> None:
        """
        Persist an API token row.

        :param token: ``ApiToken`` row.
        """
        await self._automation_ha.add_api_token(token)

    async def delete_api_token(self, token: ApiToken) -> None:
        """
        Delete an API token row.

        :param token: row to delete.
        """
        await self._automation_ha.delete_api_token(token)

    async def acquire_or_renew_lease(self, role: str, backend_id: UUID, now: datetime, expires_at: datetime) -> HaLease:
        """
        Atomically acquire an expired/absent HA lease or renew an active lease already held by ``backend_id``.

        :param role: leader election role name (for example ``collector`` or ``task_engine``).
        :param backend_id: candidate backend replica UUID.
        :param now: current UTC timestamp.
        :param expires_at: new lease expiry UTC timestamp if acquired/renewed.
        """
        return await self._automation_ha.acquire_or_renew_lease(role, backend_id, now, expires_at)

    async def step_down_lease(self, role: str, backend_id: UUID, now: datetime) -> HaLease | None:
        """
        Relinquish an active HA lease immediately so a standby replica can take over.

        :param role: role name.
        :param backend_id: current leader backend UUID.
        :param now: current UTC timestamp.
        """
        return await self._automation_ha.step_down_lease(role, backend_id, now)

    async def upsert_replica(
        self, backend_id: UUID, hostname: str, now: datetime, version: str = DEFAULT_REPLICA_VERSION
    ) -> BackendReplica:
        """
        Register or update heartbeat timestamp for a backend replica.

        :param backend_id: replica UUID.
        :param hostname: host name or container id.
        :param now: current UTC timestamp.
        :param version: build version string.
        """
        return await self._automation_ha.upsert_replica(backend_id, hostname, now, version=version)

    async def list_ha_state(self) -> tuple[list[HaLease], list[BackendReplica]]:
        """
        Return all HA leader leases and registered backend replicas.

        :return: All HA leader leases and registered backend replicas.
        """
        return await self._automation_ha.list_ha_state()
