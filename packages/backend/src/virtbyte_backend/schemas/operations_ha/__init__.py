"""
Request and response schemas for Slice 23 (Monitoring), Slice 24 (Automation), and Slice 28 (HA).
"""

from virtbyte_backend.schemas.operations_ha.automation_ha import (
    ApiTokenCreate,
    ApiTokenCreatedView,
    ApiTokenView,
    BackendReplicaView,
    HaClusterStatusView,
    HaLeaseView,
    ResourceProfileCreate,
    ResourceProfileView,
    ScheduledTaskCreate,
    ScheduledTaskRunResult,
    ScheduledTaskView,
)
from virtbyte_backend.schemas.operations_ha.monitoring import (
    AlarmEventView,
    AlarmRuleCreate,
    AlarmRuleView,
    AlarmTestResult,
    CapacityForecastView,
    LogSearchEntryView,
    MetricSampleCreate,
    MetricSampleView,
)

__all__ = [
    "AlarmEventView",
    "AlarmRuleCreate",
    "AlarmRuleView",
    "AlarmTestResult",
    "ApiTokenCreate",
    "ApiTokenCreatedView",
    "ApiTokenView",
    "BackendReplicaView",
    "CapacityForecastView",
    "HaClusterStatusView",
    "HaLeaseView",
    "LogSearchEntryView",
    "MetricSampleCreate",
    "MetricSampleView",
    "ResourceProfileCreate",
    "ResourceProfileView",
    "ScheduledTaskCreate",
    "ScheduledTaskRunResult",
    "ScheduledTaskView",
]
