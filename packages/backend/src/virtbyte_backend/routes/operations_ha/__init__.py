"""
HTTP routes for Slice 23 (Monitoring), Slice 24 (Automation), and Slice 28 (Control Plane HA).
"""

from virtbyte_backend.routes.operations_ha.automation_ha import automation_router, ha_router
from virtbyte_backend.routes.operations_ha.monitoring import monitoring_router

__all__ = ["automation_router", "ha_router", "monitoring_router"]
