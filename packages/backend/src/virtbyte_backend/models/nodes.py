"""
Nodes: hosts that run an agent, with their last observation and intent.
"""

import uuid
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, LargeBinary, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from virtbyte_backend.models.base import Base

__all__ = ["Node"]

SHA256_BYTES: Final[int] = 32


class Node(Base):
    """
    A host the backend polls; its certificate pin, not its name, is its identity.
    """

    __tablename__ = "nodes"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        CheckConstraint(f"octet_length(certificate_sha256) = {SHA256_BYTES}", name="pin_size"),
        CheckConstraint("configuration_version >= 0", name="version_non_negative"),
        CheckConstraint(
            "(maintenance AND maintenance_reason IS NOT NULL"
            " AND length(maintenance_reason) BETWEEN 1 AND 512)"
            " OR (NOT maintenance AND maintenance_reason IS NULL)",
            name="maintenance_reason_valid",
        ),
        Index("ix_nodes_cluster_cursor", "cluster_id", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id"))
    name: Mapped[str] = mapped_column(String)
    # The agent URL the collector calls, for example ``https://host:8443``.
    endpoint: Mapped[str] = mapped_column(String)
    # SHA-256 of the agent's leaf certificate (DER); a connection must present it.
    certificate_sha256: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    maintenance: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    maintenance_reason: Mapped[str | None] = mapped_column(String, default=None)
    configuration_version: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    # Backend receipt times: agent clocks are never trusted for freshness.
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    connection_error: Mapped[str | None] = mapped_column(String, default=None)
    host: Mapped[dict[str, Any] | None] = mapped_column(JSONB, default=None)
    host_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    host_error: Mapped[str | None] = mapped_column(String, default=None)
    hypervisor: Mapped[dict[str, Any] | None] = mapped_column(JSONB, default=None)
    hypervisor_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    hypervisor_error: Mapped[str | None] = mapped_column(String, default=None)
    # What the agent said it may do, for example ``vm-actions-v1``.
    capabilities: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    collected_at_unix_ms: Mapped[int | None] = mapped_column(BigInteger, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
