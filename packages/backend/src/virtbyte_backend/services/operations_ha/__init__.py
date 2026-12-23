"""
Services for Slice 23 (Monitoring), Slice 24 (Automation), and Slice 28 (Control Plane HA).
"""

from virtbyte_backend.services.operations_ha.automation import AutomationService, VmPowerDispatcher
from virtbyte_backend.services.operations_ha.cluster_ha import ClusterHaService
from virtbyte_backend.services.operations_ha.monitoring import MonitoringService

__all__ = ["AutomationService", "ClusterHaService", "MonitoringService", "VmPowerDispatcher"]
