"""
Request and response schemas for global and per-project user resource quotas.
"""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.domain.compute import UserResourceUsage
from virtbyte_backend.models import IdentityUser, UserQuota
from virtbyte_backend.schemas.common import unix_ms

__all__ = [
    "MyQuotasOverview",
    "UserQuotaStatusView",
    "UserQuotaUpsertRequest",
    "UserQuotaUsageView",
]


class UserQuotaUpsertRequest(BaseModel):
    """
    Set or update optional per-user resource caps; ``None`` leaves a metric unlimited.
    """

    model_config = ConfigDict(extra="forbid")

    max_vms: int | None = Field(default=None, ge=0)
    max_vcpus: int | None = Field(default=None, ge=0)
    max_memory_bytes: int | None = Field(default=None, ge=0)
    max_disk_bytes: int | None = Field(default=None, ge=0)
    max_snapshot_bytes: int | None = Field(default=None, ge=0)
    max_backup_bytes: int | None = Field(default=None, ge=0)


class UserQuotaUsageView(BaseModel):
    """
    Live compute, disk, snapshot and backup consumption owned by a user.
    """

    vms: int
    vcpus: int
    memory_bytes: int
    disk_bytes: int
    snapshot_bytes: int
    backup_bytes: int

    @classmethod
    def of(cls, usage: UserResourceUsage) -> UserQuotaUsageView:
        """
        Convert a domain ``UserResourceUsage`` into an API model.

        :param usage: calculated footprint.
        """
        return cls(
            vms=usage.vms,
            vcpus=usage.vcpus,
            memory_bytes=usage.memory_bytes,
            disk_bytes=usage.disk_bytes,
            snapshot_bytes=usage.snapshot_bytes,
            backup_bytes=usage.backup_bytes,
        )


class UserQuotaStatusView(BaseModel):
    """
    Configured per-user quota limits paired with current usage inside its scope.
    """

    id: UUID
    user_id: UUID
    username: str | None = None
    display_name: str | None = None
    project_id: UUID | None = None
    project_name: str | None = None
    max_vms: int | None = None
    max_vcpus: int | None = None
    max_memory_bytes: int | None = None
    max_disk_bytes: int | None = None
    max_snapshot_bytes: int | None = None
    max_backup_bytes: int | None = None
    used: UserQuotaUsageView
    updated_at_unix_ms: int

    @classmethod
    def of(
        cls,
        row: UserQuota,
        usage: UserResourceUsage,
        *,
        user: IdentityUser | None = None,
        project_name: str | None = None,
    ) -> UserQuotaStatusView:
        """
        Build a ``UserQuotaStatusView`` from an ORM row and usage snapshot.

        :param row: quota ORM row.
        :param usage: current live footprint in ``row``'s scope.
        :param user: resolved user account.
        :param project_name: resolved project name when project-scoped.
        :return: A ``UserQuotaStatusView`` from an ORM row and usage snapshot.
        """
        return cls(
            id=row.id,
            user_id=row.user_id,
            username=user.username if user else None,
            display_name=user.display_name if user else None,
            project_id=row.project_id,
            project_name=project_name,
            max_vms=row.max_vms,
            max_vcpus=row.max_vcpus,
            max_memory_bytes=row.max_memory_bytes,
            max_disk_bytes=row.max_disk_bytes,
            max_snapshot_bytes=row.max_snapshot_bytes,
            max_backup_bytes=row.max_backup_bytes,
            used=UserQuotaUsageView.of(usage),
            updated_at_unix_ms=unix_ms(row.updated_at),
        )


class MyQuotasOverview(BaseModel):
    """
    Caller's own global and per-project quotas paired with live resource consumption.
    """

    user_id: UUID | None = None
    global_quota: UserQuotaStatusView | None = None
    project_quotas: list[UserQuotaStatusView] = Field(default_factory=list)
    global_used: UserQuotaUsageView
