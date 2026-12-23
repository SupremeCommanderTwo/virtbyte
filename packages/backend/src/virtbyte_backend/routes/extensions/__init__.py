"""
API routes for QEMU guest agent, host passthrough, NIC filters, S3 backup targets, SSH vault, and snippets.
"""

from virtbyte_backend.routes.extensions import backups_vault, guest_devices
from virtbyte_backend.routes.extensions.routers import node_extensions_router, project_extensions_router

__all__ = ["node_extensions_router", "project_extensions_router"]

node_extensions_router.include_router(guest_devices.node_extensions_router)
project_extensions_router.include_router(backups_vault.project_extensions_router)
project_extensions_router.include_router(guest_devices.project_extensions_router)
