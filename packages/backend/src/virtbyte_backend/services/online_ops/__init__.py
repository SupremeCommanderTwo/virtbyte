"""
Backend admission service for online VM operations (Slice 19): hot-plug, disk resize and VM cloning.
"""

from virtbyte_backend.services.online_ops.service import OnlineOpsService

__all__ = ["OnlineOpsService"]
