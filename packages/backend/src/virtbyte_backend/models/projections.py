"""
Shared read projections of ORM rows for queries and API response construction.
"""

from dataclasses import dataclass
from uuid import UUID

from virtbyte_backend.models import DiscoveredVm, DiskAttachment, ManagedVm, Node, VirtualDisk

__all__ = ["DiskRecord", "VmView"]


@dataclass(frozen=True, slots=True)
class VmView:
    """
    A managed VM with its node, the latest periodic observation of its guest, and its unfinished task.
    """

    vm: ManagedVm
    node: Node
    guest: DiscoveredVm | None
    active_task_id: UUID | None


@dataclass(frozen=True, slots=True)
class DiskRecord:
    """
    A disk with the VM it belongs to, active attachment state, cleanup fence and receipt proof.
    """

    disk: VirtualDisk
    vm: ManagedVm
    active_attachment: DiskAttachment | None = None
    cleanup_retired: bool = False
    retention_verified: bool = False
