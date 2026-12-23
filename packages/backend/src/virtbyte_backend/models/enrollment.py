"""
Enrollment invitations and the audit trail of management actions.
"""

import uuid
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, LargeBinary, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from virtbyte_backend.models.base import Base

__all__ = ["Enrollment", "ManagementAudit"]

SHA256_BYTES: Final[int] = 32


class Enrollment(Base):
    """
    A single-use invitation that admits one agent as one node.
    """

    __tablename__ = "enrollments"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        CheckConstraint("kind IN ('local', 'remote')", name="kind_known"),
        CheckConstraint(f"octet_length(token_hash) = {SHA256_BYTES}", name="token_hash_size"),
        CheckConstraint("(csr_hash IS NULL) = (result IS NULL)", name="consumed_whole"),
        Index("ix_enrollments_cluster_cursor", "cluster_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id"))
    # The node this invitation creates; the row in ``nodes`` appears on admission.
    node_id: Mapped[UUID] = mapped_column(unique=True, default=uuid.uuid7)
    name: Mapped[str] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    # Where the backend will reach the agent once it is admitted.
    agent_endpoint: Mapped[str] = mapped_column(String)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Set when the invitation is consumed; a retry must present the same request.
    csr_hash: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    public_key_hash: Mapped[bytes | None] = mapped_column(LargeBinary, unique=True, default=None)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ManagementAudit(Base):
    """
    An immutable record of a management action.
    """

    __tablename__ = "management_audit"
    __table_args__ = (Index("ix_management_audit_node_cursor", "node_id", "id"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id"))
    enrollment_id: Mapped[UUID | None] = mapped_column(ForeignKey("enrollments.id"), default=None)
    node_id: Mapped[UUID | None] = mapped_column(ForeignKey("nodes.id"), default=None)
    action: Mapped[str] = mapped_column(String)
    actor: Mapped[str] = mapped_column(String)
    request_id: Mapped[str] = mapped_column(String)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
