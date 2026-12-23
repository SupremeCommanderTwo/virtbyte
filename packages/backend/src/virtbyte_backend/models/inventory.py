"""
Discovered libvirt domains and the infrastructure events about them.
"""

import uuid
from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from virtbyte_backend.models.base import Base

__all__ = ["DiscoveredVm", "InfrastructureEvent"]


class DiscoveredVm(Base):
    """
    A domain a node's libvirt reported; discovery adopts and manages nothing.
    """

    __tablename__ = "discovered_vms"
    __table_args__ = (
        UniqueConstraint("node_id", "domain_uuid", name="uq_discovered_vms_domain"),
        CheckConstraint("length(name) BETWEEN 1 AND 512", name="name_length"),
        CheckConstraint("vcpus >= 0 AND memory_bytes >= 0", name="size_non_negative"),
        Index("ix_discovered_vms_state", "state"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    # The libvirt domain UUID: unique on its node, not necessarily across nodes.
    domain_uuid: Mapped[UUID] = mapped_column()
    name: Mapped[str] = mapped_column(String)
    state: Mapped[str] = mapped_column(String)
    vcpus: Mapped[int] = mapped_column(BigInteger)
    memory_bytes: Mapped[int] = mapped_column(BigInteger)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state_changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class InfrastructureEvent(Base):
    """
    A fact the collector observed; the table is pruned after the retention.
    """

    __tablename__ = "infrastructure_events"
    __table_args__ = (Index("ix_infrastructure_events_node", "node_id", "id"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id"))
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    kind: Mapped[str] = mapped_column(String)
    domain_uuid: Mapped[UUID | None] = mapped_column(default=None)
    details: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict, server_default="{}")
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
