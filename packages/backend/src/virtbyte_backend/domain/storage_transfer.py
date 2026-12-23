"""
Typed destination, stream, and attribution of storage import operations.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import UUID

__all__ = ["PoolDestination", "ResourceAttribution", "UploadStream"]


@dataclass(frozen=True, slots=True)
class PoolDestination:
    """
    Host node and libvirt pool selected for a stored artifact.
    """

    node_id: UUID
    pool_uuid: UUID
    volume_name: str | None = None


@dataclass(frozen=True, slots=True)
class ResourceAttribution:
    """
    Acting principal label and intended resource owner.
    """

    actor: str
    owner_user_id: UUID | None


@dataclass(frozen=True, slots=True)
class UploadStream[LengthT: int | None]:
    """
    Incoming upload stream and its declared length.
    """

    chunks: AsyncIterator[bytes]
    declared_bytes: LengthT
