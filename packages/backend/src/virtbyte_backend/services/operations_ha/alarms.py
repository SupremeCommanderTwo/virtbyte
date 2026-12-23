"""
Threshold evaluation and notification for ingested metric samples.
"""

from datetime import datetime, timedelta
from uuid import uuid7

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.operations_ha import (
    alarm_triggered,
    metric_value,
)
from virtbyte_backend.models import AlarmEvent, AlarmRule, MetricSample
from virtbyte_backend.repositories.operations_ha import OperationsHaRepository
from virtbyte_backend.schemas.operations_ha import (
    AlarmEventView,
)
from virtbyte_backend.services.operations_ha.notifications import (
    AlarmNotification,
    AlertDeliveryConfig,
    dispatch_alarm_notifications,
)

__all__ = ["evaluate_alarms"]


async def evaluate_alarms(
    ops: OperationsHaRepository, sample: MetricSample, clock: Clock, config: AlertDeliveryConfig
) -> list[AlarmEventView]:
    """
    Evaluate eligible rules, respecting cooldowns, and persist triggered events.

    :param ops: monitoring repository.
    :param sample: ingested sample.
    :param clock: timestamp source.
    :param config: notification delivery configuration.
    """
    rules = await ops.list_alarm_rules()
    triggered: list[AlarmEventView] = []
    now = clock()
    for rule in rules:
        observed = await _trigger_value(ops, rule, sample, now)
        if observed is None:
            continue

        notification = AlarmNotification(uuid7(), sample.target_kind, sample.target_id, observed, now)
        triggered.append(await _fire_alarm(ops, rule, notification, config))

    return triggered


async def _trigger_value(
    ops: OperationsHaRepository, rule: AlarmRule, sample: MetricSample, now: datetime
) -> float | None:
    """
    Return a metric that triggers this enabled rule when it is outside cooldown.

    :param ops: monitoring repository.
    :param rule: candidate alarm.
    :param sample: metric sample.
    :param now: evaluation timestamp.
    :return: A metric that triggers this enabled rule when it is outside cooldown.
    """
    if not rule.enabled or rule.target_kind != sample.target_kind:
        return None

    if rule.target_id is not None and rule.target_id != sample.target_id:
        return None

    observed = metric_value(rule.metric, sample)
    if not alarm_triggered(rule.operator, observed, rule.threshold):
        return None

    if rule.cooldown_seconds > 0:
        since = now - timedelta(seconds=rule.cooldown_seconds)
        recently_fired = await ops.has_recent_alarm_event(rule.id, sample.target_kind, sample.target_id, since=since)
        if recently_fired:
            return None

    return observed


async def _fire_alarm(
    ops: OperationsHaRepository, rule: AlarmRule, notification: AlarmNotification, config: AlertDeliveryConfig
) -> AlarmEventView:
    """
    Dispatch and record one alarm event.

    :param ops: monitoring repository.
    :param rule: triggered rule.
    :param notification: triggering observation and event identity.
    :param config: notification delivery configuration.
    """
    notify_status = await dispatch_alarm_notifications(rule, notification, config)
    ev = AlarmEvent(
        id=notification.event_id,
        rule_id=rule.id,
        target_kind=notification.target_kind,
        target_id=notification.target_id,
        observed_value=notification.observed,
        threshold=rule.threshold,
        state="FIRING",
        notification_status=notify_status,
        message=f"{rule.name}: {rule.metric}={notification.observed:.2f} ({rule.operator} {rule.threshold:.2f})",
        triggered_at=notification.triggered_at,
    )
    await ops.add_alarm_event(ev)
    return AlarmEventView.of(ev)
