"""
HTTP routes for telemetry metrics, alarm rules, log search, and capacity forecasts.
"""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status

from virtbyte_backend.dependencies import (
    current_principal,
    get_monitoring_service,
    platform_admin,
    require_csrf,
)
from virtbyte_backend.domain.principals import Principal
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
from virtbyte_backend.services.operations_ha import MonitoringService

__all__ = ["monitoring_router"]

monitoring_router = APIRouter(prefix="/api/v1/monitoring", tags=["monitoring"])


@monitoring_router.post("/metrics", dependencies=[Depends(require_csrf), Depends(platform_admin)])
async def ingest_metric_sample(
    body: MetricSampleCreate,
    mon: Annotated[MonitoringService, Depends(get_monitoring_service)],
) -> dict[str, object]:
    """
    Ingest a telemetry metric point and evaluate matching threshold alarms; platform admins only.

    :param body: metric sample payload.
    :param mon: monitoring service.
    """
    sample, events = await mon.ingest_metric(body)
    return {"sample": sample.model_dump(), "triggered_alarms": [ev.model_dump() for ev in events]}


@monitoring_router.get("/metrics/{target_kind}/{target_id}")
async def list_metric_history(
    target_kind: str,
    target_id: UUID,
    principal: Annotated[Principal, Depends(current_principal)],
    mon: Annotated[MonitoringService, Depends(get_monitoring_service)],
    since: datetime | None = None,
    limit: int = Query(120, ge=1, le=500),
) -> list[MetricSampleView]:
    """
    Query time-series metrics for charting node or VM utilization.

    :param target_kind: ``node`` or ``vm``.
    :param target_id: node or VM UUID.
    :param principal: signed-in caller.
    :param mon: monitoring service.
    :param since: optional lower UTC timestamp bound.
    :param limit: max sample points.
    """
    await mon.require_metric_access(principal, target_kind, target_id)
    return await mon.get_metrics(target_kind, target_id, since=since, limit=limit)


@monitoring_router.get("/alarms", dependencies=[Depends(current_principal)])
async def list_alarms(
    mon: Annotated[MonitoringService, Depends(get_monitoring_service)],
    project_id: UUID | None = None,
) -> list[AlarmRuleView]:
    """
    List configured threshold alarm rules.

    :param mon: monitoring service.
    :param project_id: optional project scope filter.
    :return: The list of configured threshold alarm rules.
    """
    return await mon.list_alarm_rules(project_id=project_id)


@monitoring_router.post(
    "/alarms",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def create_alarm(
    body: AlarmRuleCreate,
    mon: Annotated[MonitoringService, Depends(get_monitoring_service)],
) -> AlarmRuleView:
    """
    Create a threshold alarm rule with optional email or webhook notifications; platform admins only.

    :param body: alarm rule definition.
    :param mon: monitoring service.
    """
    return await mon.create_alarm_rule(body)


@monitoring_router.delete(
    "/alarms/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def delete_alarm(
    rule_id: UUID,
    mon: Annotated[MonitoringService, Depends(get_monitoring_service)],
) -> None:
    """
    Delete a threshold alarm rule; platform admins only.

    :param rule_id: alarm rule UUID.
    :param mon: monitoring service.
    """
    await mon.delete_alarm_rule(rule_id)


@monitoring_router.post(
    "/alarms/{rule_id}/test",
    response_model=AlarmTestResult,
    dependencies=[Depends(require_csrf), Depends(platform_admin)],
)
async def test_alarm_rule(
    rule_id: UUID,
    mon: Annotated[MonitoringService, Depends(get_monitoring_service)],
) -> AlarmTestResult:
    """
    Trigger a synthetic test webhook/email delivery for an alarm rule; platform admins only.

    :param rule_id: alarm rule UUID.
    :param mon: monitoring service.
    """
    return await mon.test_alarm_rule(rule_id)


@monitoring_router.get("/alarm-events", dependencies=[Depends(current_principal)])
async def list_alarm_events(
    mon: Annotated[MonitoringService, Depends(get_monitoring_service)],
    rule_id: UUID | None = None,
    limit: int = Query(100, ge=1, le=500),
) -> list[AlarmEventView]:
    """
    List triggered alarm events.

    :param mon: monitoring service.
    :param rule_id: optional rule filter.
    :param limit: max rows returned.
    :return: The list of triggered alarm events.
    """
    return await mon.list_alarm_events(rule_id=rule_id, limit=limit)


@monitoring_router.get("/logs", dependencies=[Depends(platform_admin)])
async def search_logs(
    mon: Annotated[MonitoringService, Depends(get_monitoring_service)],
    q: str | None = None,
    project_id: UUID | None = None,
    limit: int = Query(100, ge=1, le=500),
) -> list[LogSearchEntryView]:
    """
    Search compute and infrastructure event logs; platform admins only.

    :param mon: monitoring service.
    :param q: optional literal search text.
    :param project_id: optional project UUID filter.
    :param limit: max entries returned.
    """
    return await mon.search_logs(query=q, project_id=project_id, limit=limit)


@monitoring_router.get("/capacity", dependencies=[Depends(platform_admin)])
async def get_capacity_forecast(
    mon: Annotated[MonitoringService, Depends(get_monitoring_service)],
) -> CapacityForecastView:
    """
    Return cluster capacity planning headroom and saturation indicators; platform admins only.

    :param mon: monitoring service.
    :return: Cluster capacity planning headroom and saturation indicators; platform admins only.
    """
    return await mon.capacity_forecast()
