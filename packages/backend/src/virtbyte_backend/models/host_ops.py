"""
Host lifecycle audit records: maintenance drain and patch runs.
"""

import uuid
from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from virtbyte_backend.models.base import Base

__all__ = ["HostPatchRun"]


class HostPatchRun(Base):
    """
    One patch inspection or application run recorded against a managed host node.
    """

    __tablename__ = "host_patch_runs"
    __table_args__ = (
        CheckConstraint("action IN ('check', 'apply')", name="action_known"),
        CheckConstraint("state IN ('SUCCEEDED', 'FAILED')", name="state_known"),
        Index("ix_host_patch_runs_node", "node_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    actor: Mapped[str] = mapped_column(String)
    action: Mapped[str] = mapped_column(String)
    state: Mapped[str] = mapped_column(String)
    security_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    reboot_required: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    packages: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list, server_default="[]")
    error: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
