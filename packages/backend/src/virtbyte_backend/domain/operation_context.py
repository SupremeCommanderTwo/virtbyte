"""
Attribution and idempotency metadata for a mutation.
"""

from dataclasses import dataclass
from uuid import UUID

__all__ = ["AuditContext", "CreationContext", "OperationContext"]


@dataclass(frozen=True, slots=True)
class AuditContext:
    """
    Who requested an operation and its correlation ID.
    """

    actor: str
    request_id: str


@dataclass(frozen=True, slots=True)
class OperationContext(AuditContext):
    """
    Audit metadata and idempotency key for a mutation.
    """

    key: str


@dataclass(frozen=True, slots=True)
class CreationContext(OperationContext):
    """
    Mutation identity and intended owner of the newly created resource.
    """

    owner_user_id: UUID | None = None
