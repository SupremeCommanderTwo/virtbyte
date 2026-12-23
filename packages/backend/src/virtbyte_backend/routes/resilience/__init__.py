"""
HTTP routes for Live Migration (Slice 29), Cluster HA & DRS (Slice 30), and Fault Tolerance (Slice 31).
"""

from virtbyte_backend.routes.resilience.cluster_resilience import cluster_resilience_router
from virtbyte_backend.routes.resilience.proactive_dpm import proactive_dpm_router
from virtbyte_backend.routes.resilience.vm_resilience import vm_resilience_router

__all__ = ["cluster_resilience_router", "proactive_dpm_router", "vm_resilience_router"]
