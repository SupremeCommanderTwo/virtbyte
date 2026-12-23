"""
HTTP API for host storage pools, datastore browser, policies, ISO library, disk moves, and OVA.
"""

from virtbyte_backend.routes.storage.datastore_clusters import datastore_clusters_router
from virtbyte_backend.routes.storage.disk_ops import project_disk_ops_router, storage_compliance_router
from virtbyte_backend.routes.storage.isos_ova import project_storage_router
from virtbyte_backend.routes.storage.pools import storage_admin_router

__all__ = [
    "datastore_clusters_router",
    "project_disk_ops_router",
    "project_storage_router",
    "storage_admin_router",
    "storage_compliance_router",
]
