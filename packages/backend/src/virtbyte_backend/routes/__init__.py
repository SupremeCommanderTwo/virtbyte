"""
The browser API's routers, in registration order.
"""

from fastapi import APIRouter

from virtbyte_backend.routes import backups as backups_api
from virtbyte_backend.routes import browser_media as media_api
from virtbyte_backend.routes import clusters as clusters_api
from virtbyte_backend.routes import compute as compute_api
from virtbyte_backend.routes import console as console_api
from virtbyte_backend.routes import enrollment as enrollment_api
from virtbyte_backend.routes import enterprise as enterprise_api
from virtbyte_backend.routes import extensions as extensions_api
from virtbyte_backend.routes import folders as folders_api
from virtbyte_backend.routes import health, metrics
from virtbyte_backend.routes import host_compliance as host_compliance_api
from virtbyte_backend.routes import host_lifecycle as host_lifecycle_api
from virtbyte_backend.routes import identity as auth_api
from virtbyte_backend.routes import images as images_api
from virtbyte_backend.routes import inventory as inventory_api
from virtbyte_backend.routes import kms_federation as kms_federation_api
from virtbyte_backend.routes import libraries as libraries_api
from virtbyte_backend.routes import live_events as live_events_api
from virtbyte_backend.routes import management as management_api
from virtbyte_backend.routes import networking as networking_api
from virtbyte_backend.routes import nodes as nodes_api
from virtbyte_backend.routes import online_ops as online_ops_api
from virtbyte_backend.routes import operations_ha as ops_ha_api
from virtbyte_backend.routes import projects as projects_api
from virtbyte_backend.routes import provisioning as provisioning_api
from virtbyte_backend.routes import resilience as resilience_api
from virtbyte_backend.routes import snapshots as snapshots_api
from virtbyte_backend.routes import storage as storage_api
from virtbyte_backend.routes import tags as tags_api
from virtbyte_backend.routes import templates as templates_api
from virtbyte_backend.routes import user_quotas as user_quotas_api
from virtbyte_backend.routes import vapps as vapps_api
from virtbyte_backend.routes import vds as vds_api

__all__ = ["ROUTERS"]

ROUTERS: tuple[APIRouter, ...] = (
    auth_api.router,
    auth_api.users_router,
    enterprise_api.identity_router,
    enterprise_api.acl_router,
    enterprise_api.tenancy_router,
    projects_api.router,
    clusters_api.router,
    nodes_api.router,
    host_lifecycle_api.router,
    host_compliance_api.router,
    inventory_api.vms_router,
    inventory_api.events_router,
    live_events_api.router,
    live_events_api.project_router,
    inventory_api.pools_router,
    inventory_api.networks_router,
    networking_api.networks_router,
    networking_api.project_networking_router,
    vds_api.router,
    compute_api.router,
    images_api.router,
    provisioning_api.router,
    management_api.router,
    online_ops_api.router,
    resilience_api.vm_resilience_router,
    resilience_api.cluster_resilience_router,
    resilience_api.proactive_dpm_router,
    kms_federation_api.router,
    console_api.router,
    media_api.router,
    snapshots_api.router,
    backups_api.router,
    storage_api.storage_admin_router,
    storage_api.datastore_clusters_router,
    storage_api.storage_compliance_router,
    storage_api.project_storage_router,
    storage_api.project_disk_ops_router,
    templates_api.router,
    libraries_api.router,
    user_quotas_api.router,
    tags_api.router,
    vapps_api.router,
    folders_api.router,
    ops_ha_api.monitoring_router,
    ops_ha_api.automation_router,
    ops_ha_api.ha_router,
    extensions_api.node_extensions_router,
    extensions_api.project_extensions_router,
    enrollment_api.router,
    health.router,
    metrics.router,
)
