"""
Control-plane services for QGA, PCI/USB host passthrough, S3 backup replication, NIC filters, SSH vault & snippets.
"""

from virtbyte_backend.services.extensions.backup_vault import _LEGACY_TARGET_KEY_PEPPER
from virtbyte_backend.services.extensions.port import ExtensionAgentPort
from virtbyte_backend.services.extensions.service import ExtensionsService

__all__ = ["_LEGACY_TARGET_KEY_PEPPER", "ExtensionAgentPort", "ExtensionsService"]
