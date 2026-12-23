"""
Automation schedules, resource profiles, API tokens, and control-plane HA status schemas.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.models import ApiToken, BackendReplica, HaLease, ResourceProfile, ScheduledTask
from virtbyte_backend.schemas.common import unix_ms

__all__ = [
    "ApiTokenCreate",
    "ApiTokenCreatedView",
    "ApiTokenView",
    "BackendReplicaView",
    "HaClusterStatusView",
    "HaLeaseView",
    "ResourceProfileCreate",
    "ResourceProfileView",
    "ScheduledTaskCreate",
    "ScheduledTaskRunResult",
    "ScheduledTaskView",
]


class ScheduledTaskCreate(BaseModel):
    """
    Define a recurring scheduled task for a VM or project.
    """

    model_config = ConfigDict(extra="forbid")

    vm_id: UUID | None = None
    name: str = Field(min_length=1, max_length=128)
    action: Literal["start", "shutdown", "snapshot", "backup", "sample_usage"]
    cron_expr: str = Field(min_length=9, max_length=64)
    payload: dict[str, object] = Field(default_factory=dict)
    enabled: bool = True


class ScheduledTaskView(BaseModel):
    """
    Stored recurring automation schedule.
    """

    id: UUID
    project_id: UUID
    vm_id: UUID | None
    name: str
    action: str
    cron_expr: str
    payload: dict[str, object]
    enabled: bool
    next_run_at_unix_ms: int
    last_run_at_unix_ms: int | None
    last_status: str | None
    created_at_unix_ms: int

    @classmethod
    def of(cls, task: ScheduledTask) -> ScheduledTaskView:
        """
        Build API view from ``ScheduledTask``.

        :param task: schedule row.
        :return: API view from ``ScheduledTask``.
        """
        return cls(
            id=task.id,
            project_id=task.project_id,
            vm_id=task.vm_id,
            name=task.name,
            action=task.action,
            cron_expr=task.cron_expr,
            payload=dict(task.payload or {}),
            enabled=task.enabled,
            next_run_at_unix_ms=unix_ms(task.next_run_at),
            last_run_at_unix_ms=unix_ms(task.last_run_at) if task.last_run_at else None,
            last_status=task.last_status,
            created_at_unix_ms=unix_ms(task.created_at),
        )


class ScheduledTaskRunResult(BaseModel):
    """
    Outcome of triggering or executing a due automation schedule.
    """

    schedule_id: UUID
    status: str
    next_run_at_unix_ms: int


class ResourceProfileCreate(BaseModel):
    """
    Define a reusable VM hardware or host baseline configuration profile.
    """

    model_config = ConfigDict(extra="forbid")

    kind: Literal["vm", "host"]
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=512)
    spec: dict[str, object] = Field(default_factory=dict)


class ResourceProfileView(BaseModel):
    """
    Reusable VM or host profile view.
    """

    id: UUID
    kind: str
    name: str
    description: str
    spec: dict[str, object]
    created_at_unix_ms: int

    @classmethod
    def of(cls, profile: ResourceProfile) -> ResourceProfileView:
        """
        Build API view from ``ResourceProfile``.

        :param profile: profile row.
        :return: API view from ``ResourceProfile``.
        """
        return cls(
            id=profile.id,
            kind=profile.kind,
            name=profile.name,
            description=profile.description,
            spec=dict(profile.spec or {}),
            created_at_unix_ms=unix_ms(profile.created_at),
        )


class ApiTokenCreate(BaseModel):
    """
    Mint a scoped programmatic API token for CLI, CI or Terraform.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    platform_admin: bool = True
    scopes: list[str] = Field(default_factory=list, max_length=32)
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


class ApiTokenView(BaseModel):
    """
    API token metadata without the plaintext secret.
    """

    id: UUID
    name: str
    token_prefix: str
    platform_admin: bool
    scopes: list[str]
    revoked: bool
    expires_at_unix_ms: int | None
    last_used_at_unix_ms: int | None
    created_at_unix_ms: int

    @classmethod
    def of(cls, token: ApiToken) -> ApiTokenView:
        """
        Build API view from ``ApiToken``.

        :param token: stored token row.
        :return: API view from ``ApiToken``.
        """
        return cls(
            id=token.id,
            name=token.name,
            token_prefix=token.token_prefix,
            platform_admin=token.platform_admin,
            scopes=list(token.scopes or []),
            revoked=token.revoked,
            expires_at_unix_ms=unix_ms(token.expires_at) if token.expires_at else None,
            last_used_at_unix_ms=unix_ms(token.last_used_at) if token.last_used_at else None,
            created_at_unix_ms=unix_ms(token.created_at),
        )


class ApiTokenCreatedView(ApiTokenView):
    """
    Newly minted API token including its one-time plaintext Bearer value.
    """

    plaintext_token: str


class HaLeaseView(BaseModel):
    """
    Active or expired background worker leader lease record.
    """

    role: str
    leader_id: UUID
    acquired_at_unix_ms: int
    expires_at_unix_ms: int
    heartbeat_count: int
    active: bool

    @classmethod
    def of(cls, lease: HaLease, *, now: datetime) -> HaLeaseView:
        """
        Build API view from ``HaLease``.

        :param lease: lease row.
        :param now: current UTC timestamp to determine lease liveness.
        :return: API view from ``HaLease``.
        """
        return cls(
            role=lease.role,
            leader_id=lease.leader_id,
            acquired_at_unix_ms=unix_ms(lease.acquired_at),
            expires_at_unix_ms=unix_ms(lease.expires_at),
            heartbeat_count=lease.heartbeat_count,
            active=lease.expires_at > now,
        )


class BackendReplicaView(BaseModel):
    """
    Control-plane backend replica registration and heartbeat age.
    """

    id: UUID
    hostname: str
    version: str
    started_at_unix_ms: int
    last_heartbeat_at_unix_ms: int

    @classmethod
    def of(cls, replica: BackendReplica) -> BackendReplicaView:
        """
        Build API view from ``BackendReplica``.

        :param replica: replica row.
        :return: API view from ``BackendReplica``.
        """
        return cls(
            id=replica.id,
            hostname=replica.hostname,
            version=replica.version,
            started_at_unix_ms=unix_ms(replica.started_at),
            last_heartbeat_at_unix_ms=unix_ms(replica.last_heartbeat_at),
        )


class HaClusterStatusView(BaseModel):
    """
    Control-plane multi-replica HA cluster overview for the current instance.
    """

    this_backend_id: UUID
    multi_replica_ready: bool
    cross_replica_console_grants_enabled: bool
    leases: list[HaLeaseView]
    replicas: list[BackendReplicaView]
