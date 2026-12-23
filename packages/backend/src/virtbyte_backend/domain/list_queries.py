"""
Typed paging, filtering and visibility criteria for inventory and project resource lists.
"""

from dataclasses import dataclass, replace
from typing import Final, Self
from uuid import UUID

from virtbyte_backend.domain.events import EventKind
from virtbyte_contracts.observation import VmRuntimeState

__all__ = [
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "MAX_PROJECT_PAGE_SIZE",
    "AttachableDiskQuery",
    "DiscoveredVmQuery",
    "DiskQuery",
    "ImageQuery",
    "InventoryEventQuery",
    "InventoryNetworkQuery",
    "InventoryPoolQuery",
    "ManagedVmQuery",
]


DEFAULT_PAGE_SIZE: Final[int] = 50
MAX_PAGE_SIZE: Final[int] = 100
MAX_PROJECT_PAGE_SIZE: Final[int] = 200

DEFAULT_AUDIT_PAGE_SIZE: Final = 200


@dataclass(frozen=True, slots=True, kw_only=True)
class _PageQuery:
    """
    Limit shared by all cursor-based list queries.
    """

    limit: int

    def capped(self, maximum: int) -> Self:
        """
        Return the query with its page size capped.

        :param maximum: maximum permitted number of records.
        :return: The query with its page size capped.
        """
        return replace(self, limit=min(self.limit, maximum))

    def lookahead(self) -> Self:
        """
        Request one additional record to determine whether another page exists.
        """
        return replace(self, limit=self.limit + 1)


@dataclass(frozen=True, slots=True, kw_only=True)
class ManagedVmQuery(_PageQuery):
    """
    Managed VM paging, deletion status and optional ACL visibility.
    """

    after: UUID | None
    include_deleted: bool = False
    visible_to_user_id: UUID | None = None
    shared_vm_ids: set[UUID] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ImageQuery(_PageQuery):
    """
    Image version paging, search and readiness filters.
    """

    after: UUID | None
    search: str | None
    ready_only: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class DiskQuery(_PageQuery):
    """
    Disk paging and optional visibility inherited from the disk or its VM.
    """

    after: UUID | None
    visible_to_user_id: UUID | None = None
    shared_disk_ids: set[UUID] | None = None
    shared_vm_ids: set[UUID] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class AttachableDiskQuery(_PageQuery):
    """
    Retained disk paging, storage placement, search and visibility filters.
    """

    after: UUID | None
    search: str | None
    node_id: UUID | None = None
    pool_id: UUID | None = None
    visible_to_user_id: UUID | None = None
    shared_disk_ids: set[UUID] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class DiscoveredVmQuery(_PageQuery):
    """
    Discovered domain paging and physical placement, state and name filters.
    """

    after: UUID | None
    cluster_id: UUID | None
    node_id: UUID | None
    state: VmRuntimeState | None
    name_contains: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class InventoryEventQuery(_PageQuery):
    """
    Reverse chronological infrastructure event paging and filters.
    """

    before: UUID | None
    cluster_id: UUID | None
    node_id: UUID | None
    kind: EventKind | None


@dataclass(frozen=True, slots=True, kw_only=True)
class InventoryPoolQuery(_PageQuery):
    """
    Storage pool paging and optional physical placement and backend filters.
    """

    after: UUID | None
    cluster_id: UUID | None
    node_id: UUID | None
    pool_type: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class InventoryNetworkQuery(_PageQuery):
    """
    Network paging and optional physical placement filters.
    """

    after: UUID | None
    cluster_id: UUID | None
    node_id: UUID | None
