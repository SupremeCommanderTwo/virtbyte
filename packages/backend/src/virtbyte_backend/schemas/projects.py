"""
Request and response models of the projects API.
"""

from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.schemas.pagination import ForwardPage, Identified

__all__ = [
    "ProjectCreate",
    "ProjectMemberUpdate",
    "ProjectMemberView",
    "ProjectPage",
    "ProjectView",
    "ResourceOwnershipTransfer",
    "ResourceOwnershipView",
]

TIB: Final[int] = 1 << 40


class ProjectView(Identified):
    """
    A project and its quota.
    """

    model_config = ConfigDict(from_attributes=True)

    name: str
    max_vms: int
    max_vcpus: int
    max_memory_bytes: int
    max_snapshot_bytes: int = 100 << 30
    max_backup_bytes: int = 200 << 30


class ProjectPage(ForwardPage[ProjectView]):
    """
    A page of projects; ``next_after`` is the cursor of the following page.
    """


class ProjectCreate(BaseModel):
    """
    The request to create a project.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    max_vms: int = Field(default=100, ge=0)
    max_vcpus: int = Field(default=1024, ge=0)
    max_memory_bytes: int = Field(default=TIB, ge=0)
    max_snapshot_bytes: int = Field(default=100 << 30, ge=0)
    max_backup_bytes: int = Field(default=200 << 30, ge=0)


class ProjectMemberView(BaseModel):
    """
    One project member with their custom RBAC role, resource scope, and direct permissions.
    """

    user_id: UUID
    username: str | None
    display_name: str
    email: str | None
    role_id: UUID | None
    role_name: str | None
    scope: Literal["all", "own"]
    permissions: list[str] = Field(default_factory=list)
    effective_permissions: list[str] = Field(default_factory=list)
    disabled: bool


class ProjectMemberUpdate(BaseModel):
    """
    Create or update a user's project custom role, visibility scope, and direct user permissions.
    """

    model_config = ConfigDict(extra="forbid")

    role_id: UUID | None = None
    scope: Literal["all", "own"] = "all"
    permissions: list[str] = Field(default_factory=list, max_length=64)


class ResourceOwnershipTransfer(BaseModel):
    """
    Transfer ownership of a project resource (and attached children for a VM) to another user.
    """

    model_config = ConfigDict(extra="forbid")

    resource_kind: Literal["vm", "disk", "ip_allocation", "security_group", "template", "image", "iso", "backup"]
    resource_id: UUID
    owner_user_id: UUID | None = None


class ResourceOwnershipView(BaseModel):
    """
    Updated ownership assignment for a project resource.
    """

    project_id: UUID
    resource_kind: str
    resource_id: UUID
    owner_user_id: UUID | None
    owner_display_name: str | None = None
