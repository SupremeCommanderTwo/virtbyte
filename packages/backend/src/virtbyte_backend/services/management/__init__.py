"""
Admit the commands that change or remove an existing, platform-made VM.
"""

from virtbyte_backend.services.management.guards import clean_reason, require_live, require_name
from virtbyte_backend.services.management.layout import DiskLayout
from virtbyte_backend.services.management.service import ManagementService

__all__ = ["DiskLayout", "ManagementService", "clean_reason", "require_live", "require_name"]
