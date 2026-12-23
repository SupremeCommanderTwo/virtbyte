"""
Project-scoped resource identity and authorization requirements.
"""

from dataclasses import dataclass
from uuid import UUID

__all__ = ["ResourcePermission", "ResourceRef"]


@dataclass(frozen=True, slots=True)
class ResourceRef:
    """
    Identity of an object within its owning project.
    """

    project_id: UUID
    kind: str
    id: UUID


@dataclass(frozen=True, slots=True)
class ResourcePermission:
    """
    Required permission with optional resolved ownership and project visibility policy.
    """

    permission: str
    owner_user_id: UUID | None = None
    owner_known: bool = False
    missing_as_forbidden: bool = False
