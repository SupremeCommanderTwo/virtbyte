"""
Writing audit records into the caller's transaction.
"""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.models import IdentityEvent, ManagementAudit

__all__ = ["AuditRepository", "ManagementAuditTarget"]


@dataclass(frozen=True, slots=True)
class ManagementAuditTarget:
    """
    Cluster, optional host node and optional enrollment invitation of an audit action.
    """

    cluster_id: UUID
    node_id: UUID | None = None
    enrollment_id: UUID | None = None


class AuditRepository:
    """
    Adds audit records; they commit or roll back with the change they describe.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the repository.

        :param session: the unit of work's session.
        """
        self._session = session

    def identity_event(
        self, *, actor: str, action: str, user_id: UUID | None = None, project_id: UUID | None = None
    ) -> None:
        """
        Record a change to identities, memberships or projects.

        :param actor: the audit label of who acted.
        :param action: what was done, for example ``project.create``.
        :param user_id: the user affected, if any.
        :param project_id: the project affected, if any.
        """
        self._session.add(IdentityEvent(actor=actor, action=action, user_id=user_id, project_id=project_id))

    def management(
        self, target: ManagementAuditTarget, action: str, audit: AuditContext, details: dict[str, Any] | None = None
    ) -> None:
        """
        Record a management action on a cluster.

        :param target: cluster and optional node or enrollment invitation.
        :param action: what was done.
        :param audit: actor and request correlation ID.
        :param details: optional JSON audit facts.
        """
        self._session.add(
            ManagementAudit(
                cluster_id=target.cluster_id,
                node_id=target.node_id,
                enrollment_id=target.enrollment_id,
                action=action,
                actor=audit.actor,
                request_id=audit.request_id,
                details=details or {},
            )
        )
