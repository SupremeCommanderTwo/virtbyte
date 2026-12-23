"""
Projects and their quotas.
"""

import uuid
from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from virtbyte_backend.models.base import Base

__all__ = ["DEFAULT_PROJECT_ID", "Project"]

# The project every installation starts with; the baseline migration creates it.
DEFAULT_PROJECT_ID = UUID("01900000-0000-7000-8000-000000000002")


class Project(Base):
    """
    A tenant of the platform: its VMs are charged against its quota.
    """

    __tablename__ = "projects"
    __table_args__ = (
        CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        CheckConstraint("max_vms >= 0", name="max_vms_non_negative"),
        CheckConstraint("max_vcpus >= 0", name="max_vcpus_non_negative"),
        CheckConstraint("max_memory_bytes >= 0", name="max_memory_non_negative"),
        CheckConstraint("max_snapshot_bytes >= 0", name="max_snapshot_non_negative"),
        CheckConstraint("max_backup_bytes >= 0", name="max_backup_non_negative"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    name: Mapped[str] = mapped_column(String)
    max_vms: Mapped[int] = mapped_column(BigInteger, default=100)
    max_vcpus: Mapped[int] = mapped_column(BigInteger, default=1024)
    max_memory_bytes: Mapped[int] = mapped_column(BigInteger, default=1 << 40)
    max_snapshot_bytes: Mapped[int] = mapped_column(BigInteger, default=100 << 30, server_default=str(100 << 30))
    max_backup_bytes: Mapped[int] = mapped_column(BigInteger, default=200 << 30, server_default=str(200 << 30))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# Project names are unique ignoring case.
Index("uq_projects_lower_name", func.lower(Project.name), unique=True)
