"""
Telemetry ingestion, threshold alarm evaluation, log search, and capacity forecasting.
"""

from datetime import datetime
from typing import Final
from uuid import UUID, uuid7

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.operations_ha import (
    DEFAULT_ALARM_EVENT_LIMIT,
    DEFAULT_METRIC_SAMPLE_LIMIT,
    CapacityTotals,
    MeanUtilization,
    compute_capacity_forecast,
    valid_webhook_url,
)
from virtbyte_backend.domain.principals import Permission, Principal
from virtbyte_backend.errors import InvalidRequestError, NotAuthorizedError, ProjectNotFoundError
from virtbyte_backend.models import AlarmRule, MetricSample, Node
from virtbyte_backend.repositories.enterprise import EnterpriseRepository
from virtbyte_backend.repositories.operations_ha import OperationsHaRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.operations_ha import (
    AlarmEventView,
    AlarmRuleCreate,
    AlarmRuleView,
    AlarmTestResult,
    CapacityForecastView,
    LogSearchEntryView,
    MetricSampleCreate,
    MetricSampleView,
)
from virtbyte_backend.services.operations_ha.alarms import evaluate_alarms
from virtbyte_backend.services.operations_ha.notifications import (
    AlarmNotification,
    AlertDeliveryConfig,
    dispatch_alarm_notifications,
)
from virtbyte_backend.services.operations_ha.telemetry import ingest_node_and_vm_telemetry

__all__ = ["MonitoringService"]

MAX_METRIC_LIMIT: Final[int] = 500

DEFAULT_SEARCH_LOGS_LIMIT: Final = 100


class MonitoringService:
    """
    Records telemetry metrics, evaluates alarm rules, notifies webhooks/emails,
    searches compute/infrastructure logs, and forecasts cluster capacity.
    """

    def __init__(
        self,
        session: AsyncSession,
        clock: Clock,
        *,
        webhook_transport: httpx.AsyncBaseTransport | None = None,
        delivery_config: AlertDeliveryConfig | None = None,
    ) -> None:
        """
        Initialise the monitoring service.

        :param session: request database session.
        :param clock: current UTC clock.
        :param webhook_transport: optional HTTP transport for webhook dispatch (tests).
        :param delivery_config: optional SMTP/webhook signing configuration.
        """
        self._ops = OperationsHaRepository(session)
        self._enterprise = EnterpriseRepository(session)
        self._vms = ManagedVmRepository(session)
        self._clock = clock

        base = delivery_config or AlertDeliveryConfig()
        if webhook_transport is not None:
            base = AlertDeliveryConfig(
                smtp_host=base.smtp_host,
                smtp_port=base.smtp_port,
                smtp_username=base.smtp_username,
                smtp_password=base.smtp_password,
                smtp_from=base.smtp_from,
                smtp_use_tls=base.smtp_use_tls,
                smtp_use_ssl=base.smtp_use_ssl,
                smtp_timeout_seconds=base.smtp_timeout_seconds,
                webhook_signing_secret=base.webhook_signing_secret,
                transport=webhook_transport,
                smtp_sender=base.smtp_sender,
            )

        self._delivery = base

    async def ingest_metric(self, body: MetricSampleCreate) -> tuple[MetricSampleView, list[AlarmEventView]]:
        """
        Store a telemetry metric sample and evaluate matching enabled alarm rules.

        :param body: sampled telemetry counters.
        """
        sample = MetricSample(
            target_kind=body.target_kind,
            target_id=body.target_id,
            sampled_at=self._clock(),
            cpu_percent=body.cpu_percent,
            memory_used_bytes=body.memory_used_bytes,
            memory_total_bytes=body.memory_total_bytes,
            disk_read_bytes=body.disk_read_bytes,
            disk_write_bytes=body.disk_write_bytes,
            net_rx_bytes=body.net_rx_bytes,
            net_tx_bytes=body.net_tx_bytes,
        )
        await self._ops.add_metric_sample(sample)
        events = await evaluate_alarms(self._ops, sample, self._clock, self._delivery)
        return MetricSampleView.of(sample), events

    async def record_node_telemetry(
        self,
        node: Node,
        *,
        prev_vm_cpu: dict[UUID, tuple[int, int]] | None = None,
    ) -> tuple[MetricSampleView, list[AlarmEventView]] | None:
        """
        Derive host and per-VM telemetry from a freshly polled ``Node`` observation and evaluate alarms.

        :param node: updated host node ORM model.
        :param prev_vm_cpu: optional mutable cache mapping ``libvirt_uuid`` to prior ``(ms, cpu_time_ns)``.
        """
        return await ingest_node_and_vm_telemetry(
            node, vms=self._vms, ingest=self.ingest_metric, prev_vm_cpu=prev_vm_cpu
        )

    async def require_metric_access(self, principal: Principal, target_kind: str, target_id: UUID) -> None:
        """
        Verify ``principal`` is allowed to read telemetry for ``target_kind`` / ``target_id``.

        :param principal: authenticated caller.
        :param target_kind: ``node`` or ``vm``.
        :param target_id: node or VM UUID.
        :raises InvalidRequestError: if ``target_kind`` is unknown.
        :raises NotAuthorizedError: if a VM metric target belongs to an unauthorized project.
        """
        if target_kind not in ("node", "vm"):
            raise InvalidRequestError("target_kind must be node or vm")

        if target_kind == "node" or principal.platform_admin:
            return

        vm = await self._vms.get(target_id)
        if vm is None or not principal.can(vm.project_id, Permission.VIEW):
            raise NotAuthorizedError(str(target_id))

    async def get_metrics(
        self,
        target_kind: str,
        target_id: UUID,
        *,
        since: datetime | None = None,
        limit: int = DEFAULT_METRIC_SAMPLE_LIMIT,
    ) -> list[MetricSampleView]:
        """
        Return time-series metric points for a node or VM chart.

        :param target_kind: ``node`` or ``vm``.
        :param target_id: node or VM UUID.
        :param since: optional lower UTC timestamp bound.
        :param limit: maximum points returned.
        :return: Time-series metric points for a node or VM chart.
        """
        rows = await self._ops.list_metric_samples(
            target_kind, target_id, since=since, limit=min(limit, MAX_METRIC_LIMIT)
        )
        return [MetricSampleView.of(row) for row in rows]

    async def list_alarm_rules(self, *, project_id: UUID | None = None) -> list[AlarmRuleView]:
        """
        List configured alarm rules.

        :param project_id: optional project filter.
        :return: The list of configured alarm rules.
        """
        return [AlarmRuleView.of(rule) for rule in await self._ops.list_alarm_rules(project_id=project_id)]

    async def create_alarm_rule(self, body: AlarmRuleCreate) -> AlarmRuleView:
        """
        Create a threshold alarm rule after validating webhook URL format.

        :param body: alarm rule definition.
        """
        if body.webhook_url and not valid_webhook_url(body.webhook_url):
            raise InvalidRequestError("webhook_url must be a valid http:// or https:// URL")

        missing_project = body.project_id is not None and await self._enterprise.get_project(body.project_id) is None
        if missing_project:
            raise ProjectNotFoundError(str(body.project_id))

        rule = AlarmRule(
            project_id=body.project_id,
            name=body.name.strip(),
            target_kind=body.target_kind,
            target_id=body.target_id,
            metric=body.metric,
            operator=body.operator,
            threshold=body.threshold,
            enabled=body.enabled,
            webhook_url=body.webhook_url.strip() if body.webhook_url else None,
            webhook_secret=body.webhook_secret.strip() if body.webhook_secret else None,
            notify_email=body.notify_email.strip() if body.notify_email else None,
            cooldown_seconds=body.cooldown_seconds,
            created_at=self._clock(),
        )
        await self._ops.add_alarm_rule(rule)
        return AlarmRuleView.of(rule)

    async def test_alarm_rule(self, rule_id: UUID) -> AlarmTestResult:
        """
        Dispatch a synthetic test notification for ``rule_id`` without waiting for threshold breach.

        :param rule_id: target alarm rule UUID.
        """
        rule = await self._ops.get_alarm_rule(rule_id)
        if rule is None:
            raise InvalidRequestError("alarm rule not found")

        now = self._clock()
        event_id = uuid7()
        notification = AlarmNotification(
            event_id, rule.target_kind, rule.target_id or rule.id, rule.threshold, now, "alarm.test"
        )
        status_text = await dispatch_alarm_notifications(rule, notification, self._delivery)
        return AlarmTestResult(
            rule_id=rule.id,
            notification_status=status_text,
            tested_at_unix_ms=int(now.timestamp() * 1000),
        )

    async def delete_alarm_rule(self, rule_id: UUID) -> None:
        """
        Remove a configured alarm rule.

        :param rule_id: rule UUID.
        """
        rule = await self._ops.get_alarm_rule(rule_id)
        if rule is None:
            raise InvalidRequestError("alarm rule not found")

        await self._ops.delete_alarm_rule(rule)

    async def list_alarm_events(
        self, *, rule_id: UUID | None = None, limit: int = DEFAULT_ALARM_EVENT_LIMIT
    ) -> list[AlarmEventView]:
        """
        Return recent fired alarm events.

        :param rule_id: optional rule UUID filter.
        :param limit: maximum rows returned.
        :return: Recent fired alarm events.
        """
        rows = await self._ops.list_alarm_events(rule_id=rule_id, limit=min(limit, MAX_METRIC_LIMIT))
        return [AlarmEventView.of(ev) for ev in rows]

    async def search_logs(
        self, *, query: str | None = None, project_id: UUID | None = None, limit: int = DEFAULT_SEARCH_LOGS_LIMIT
    ) -> list[LogSearchEntryView]:
        """
        Search across compute operation events and host/VM infrastructure events.

        :param query: optional literal substring filter.
        :param project_id: optional project UUID filter (omits cluster-wide infra events when set).
        :param limit: maximum merged entries.
        """
        capped = max(1, min(limit, MAX_METRIC_LIMIT))
        computes = await self._ops.search_compute_events(query=query, project_id=project_id, limit=capped)
        infras = [] if project_id is not None else await self._ops.search_infra_events(query=query, limit=capped)

        entries: list[LogSearchEntryView] = [
            LogSearchEntryView(
                source="compute",
                id=c.id,
                action=c.action,
                actor=c.actor,
                summary=f"{c.action} ({c.request_id})",
                recorded_at_unix_ms=int(c.recorded_at.timestamp() * 1000),
            )
            for c in computes
        ]
        entries.extend(
            LogSearchEntryView(
                source="infrastructure",
                id=i.id,
                action=i.kind,
                actor="collector",
                summary=f"{i.kind}: {(i.details or {}).get('name') or i.domain_uuid or i.node_id}",
                recorded_at_unix_ms=int(i.recorded_at.timestamp() * 1000),
            )
            for i in infras
        )
        entries.sort(key=lambda item: item.recorded_at_unix_ms, reverse=True)
        return entries[:capped]

    async def capacity_forecast(self) -> CapacityForecastView:
        """
        Compute live cluster compute/memory utilization, headroom and saturation status.

        :return: Live cluster compute/memory utilization, headroom and saturation status.
        """
        total_cpus, reserved_vcpus, total_mem, reserved_mem, nodes = await self._ops.cluster_capacity_inputs()
        samples = await self._ops.latest_node_metrics([n.id for n in nodes])
        if samples:
            avg_cpu = sum(s.cpu_percent for s in samples) / len(samples)
            mem_ratios = [
                (s.memory_used_bytes / s.memory_total_bytes * 100.0) if s.memory_total_bytes > 0 else 0.0
                for s in samples
            ]
            avg_mem = sum(mem_ratios) / len(mem_ratios)
        else:
            avg_cpu = (reserved_vcpus / total_cpus * 100.0) if total_cpus > 0 else 0.0
            avg_mem = (reserved_mem / total_mem * 100.0) if total_mem > 0 else 0.0

        forecast = compute_capacity_forecast(
            CapacityTotals(total_cpus, reserved_vcpus, total_mem, reserved_mem), MeanUtilization(avg_cpu, avg_mem)
        )
        return CapacityForecastView.of(forecast)
