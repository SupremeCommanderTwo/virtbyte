"""
Create stopped VMs: reserve capacity, validate attached retained disks, and queue a provisioning task.
"""

from virtbyte_backend.services.provisioning.service import ProvisioningService

__all__ = ["ProvisioningService"]
