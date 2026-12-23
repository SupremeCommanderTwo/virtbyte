"""
Clusters: one inventory and placement boundary; it implies no HA or quorum.
"""

import uuid
from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from virtbyte_backend.models.base import Base

__all__ = ["DEFAULT_CLUSTER_ID", "Cluster"]

# The cluster every installation starts with; the migration creates it.
DEFAULT_CLUSTER_ID = UUID("01900000-0000-7000-8000-000000000001")


class Cluster(Base):
    """
    A group of nodes managed together.
    """

    __tablename__ = "clusters"
    __table_args__ = (CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    name: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# Cluster names are unique ignoring case.
Index("uq_clusters_lower_name", func.lower(Cluster.name), unique=True)
