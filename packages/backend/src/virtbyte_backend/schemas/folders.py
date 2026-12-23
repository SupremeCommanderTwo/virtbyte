"""
Pydantic v2 API schemas for nested vSphere inventory folders and tree items.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.domain.bulk_vm import BulkVmOperation
from virtbyte_backend.models import FolderItem, InventoryFolder
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.vsphere import BulkActionSkippedItem

__all__ = [
    "FolderBulkActionRequest",
    "FolderBulkActionResult",
    "FolderCreate",
    "FolderItemAssign",
    "FolderItemView",
    "FolderKind",
    "FolderResourceKind",
    "FolderUpdate",
    "FolderView",
    "InventoryTreeView",
]

FolderKind = Literal["vm", "template", "mixed"]
FolderResourceKind = Literal["vm", "template", "vapp"]


class _Strict(BaseModel):
    """
    Strict API schema rejecting unknown keys.
    """

    model_config = ConfigDict(extra="forbid")


class FolderCreate(_Strict):
    """
    Create a root folder or nested subfolder inside a project.
    """

    name: str = Field(min_length=1, max_length=128)
    parent_id: UUID | None = None
    kind: FolderKind = "mixed"


class FolderUpdate(_Strict):
    """
    Rename or move a folder to a different parent folder (or root).
    """

    name: str | None = Field(default=None, min_length=1, max_length=128)
    parent_id: UUID | None = None
    move_to_root: bool = False


class FolderView(BaseModel):
    """
    Serialized inventory folder with computed full breadcrumb path.
    """

    id: UUID
    project_id: UUID
    parent_id: UUID | None
    name: str
    path: str
    kind: FolderKind
    created_at: datetime

    @classmethod
    def of(cls, folder: InventoryFolder, path: str) -> FolderView:
        """
        Build a ``FolderView`` from an ORM row and breadcrumb path.

        :param folder: folder ORM row.
        :param path: computed hierarchy breadcrumb path.
        :return: A ``FolderView`` from an ORM row and breadcrumb path.
        """
        kind: FolderKind = "mixed"
        if folder.kind == "vm":
            kind = "vm"
        elif folder.kind == "template":
            kind = "template"

        return cls(
            id=folder.id,
            project_id=folder.project_id,
            parent_id=folder.parent_id,
            name=folder.name,
            path=path,
            kind=kind,
            created_at=folder.created_at,
        )


class FolderItemAssign(_Strict):
    """
    Place a project VM, template, or vApp into a folder (or remove with DELETE).
    """

    folder_id: UUID
    resource_kind: FolderResourceKind
    resource_id: UUID


class FolderItemView(BaseModel):
    """
    Placement linking one project resource to an inventory folder.
    """

    id: UUID
    folder_id: UUID
    resource_kind: FolderResourceKind
    resource_id: UUID
    assigned_at: datetime

    @classmethod
    def of(cls, item: FolderItem) -> FolderItemView:
        """
        Build a ``FolderItemView`` from an ORM row.

        :param item: folder placement ORM instance.
        :return: A ``FolderItemView`` from an ORM row.
        """
        kind: FolderResourceKind = "vm"
        if item.resource_kind == "template":
            kind = "template"
        elif item.resource_kind == "vapp":
            kind = "vapp"

        return cls(
            id=item.id,
            folder_id=item.folder_id,
            resource_kind=kind,
            resource_id=item.resource_id,
            assigned_at=item.assigned_at,
        )


class InventoryTreeView(BaseModel):
    """
    Complete project folder hierarchy plus all item placements.
    """

    folders: list[FolderView]
    items: list[FolderItemView]


class FolderBulkActionRequest(_Strict):
    """
    Execute a power or snapshot action across every VM inside a folder subtree.
    """

    operation: BulkVmOperation
    reason: str = Field(default="folder bulk operation", min_length=1, max_length=512)
    snapshot_name_prefix: str = Field(default="folder-snap", min_length=1, max_length=80)


class FolderBulkActionResult(BaseModel):
    """
    Summary of tasks queued vs VMs skipped across a folder subtree.
    """

    folder_id: UUID
    folder_path: str
    operation: BulkVmOperation
    requested_count: int
    queued: list[TaskAccepted]
    skipped: list[BulkActionSkippedItem]
