"""
Request and response schemas for Slice 22 (LDAP/SAML, custom roles, object ACLs, audit export)
and Slice 27 (tenancy quotas, metering, billing rates, showback).
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.domain.enterprise import PERMISSION_CATALOG, ShowbackReport
from virtbyte_backend.models import BillingRate, CustomRole, IdentityProvider, ObjectPermission, UsageSample
from virtbyte_backend.schemas.common import unix_ms

__all__ = [
    "AuditExportRecord",
    "BillingRateUpdate",
    "BillingRateView",
    "CustomRoleCreate",
    "CustomRoleUpdate",
    "CustomRoleView",
    "IdentityProviderCreate",
    "IdentityProviderTestResult",
    "IdentityProviderView",
    "ObjectPermissionCreate",
    "ObjectPermissionView",
    "ProjectQuotasUpdate",
    "SamlLoginBody",
    "SamlLoginResult",
    "ShowbackLineView",
    "ShowbackView",
    "TenancyOverview",
    "UsageSampleView",
]


class IdentityProviderCreate(BaseModel):
    """
    Create or configure an AD/LDAP, SAML 2.0, or OIDC (Keycloak/AD FS) identity provider.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    kind: Literal["ldap", "saml", "oidc"]
    enabled: bool = True
    config: dict[str, object] = Field(default_factory=dict)


class IdentityProviderView(BaseModel):
    """
    Configured enterprise identity provider view (redacting bind secrets).
    """

    id: UUID
    name: str
    kind: str
    enabled: bool
    config: dict[str, object]
    created_at_unix_ms: int

    @classmethod
    def of(cls, provider: IdentityProvider) -> IdentityProviderView:
        """
        Build API view of an ``IdentityProvider`` while stripping sensitive ``bind_password``.

        :param provider: stored provider row.
        :return: API view of an ``IdentityProvider`` while stripping sensitive ``bind_password``.
        """
        redacted = {
            k: ("***" if "password" in k.lower() or "secret" in k.lower() else v)
            for k, v in (provider.config or {}).items()
        }
        return cls(
            id=provider.id,
            name=provider.name,
            kind=provider.kind,
            enabled=provider.enabled,
            config=redacted,
            created_at_unix_ms=unix_ms(provider.created_at),
        )


class IdentityProviderTestResult(BaseModel):
    """
    Connectivity/configuration verification result for an AD/LDAP or SAML provider.
    """

    provider_id: UUID
    kind: str
    ok: bool
    detail: str
    login_url: str | None = None


class SamlLoginBody(BaseModel):
    """
    SAML 2.0 Assertion Consumer Service submission containing a base64 SAMLResponse.
    """

    model_config = ConfigDict(extra="forbid")

    provider_id: UUID
    saml_response_b64: str = Field(min_length=8)


class SamlLoginResult(BaseModel):
    """
    Authenticated user profile resulting from SAML assertion validation.
    """

    user_id: UUID
    issuer: str
    subject: str
    display_name: str
    groups: list[str]


class CustomRoleCreate(BaseModel):
    """
    Define a custom RBAC role composed of platform permissions.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=512)
    permissions: list[str] = Field(min_length=1, max_length=64)


class CustomRoleUpdate(BaseModel):
    """
    Update a custom RBAC role's name, description, and granted permissions.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=512)
    permissions: list[str] = Field(min_length=1, max_length=64)


class CustomRoleView(BaseModel):
    """
    Custom RBAC role definition.
    """

    id: UUID
    name: str
    description: str
    permissions: list[str]
    created_at_unix_ms: int
    available_catalog: list[str] = list(PERMISSION_CATALOG)

    @classmethod
    def of(cls, role: CustomRole) -> CustomRoleView:
        """
        Build API view from a ``CustomRole`` ORM row.

        :param role: custom role row.
        :return: API view from a ``CustomRole`` ORM row.
        """
        return cls(
            id=role.id,
            name=role.name,
            description=role.description,
            permissions=list(role.permissions or []),
            created_at_unix_ms=unix_ms(role.created_at),
        )


class ObjectPermissionCreate(BaseModel):
    """
    Grant per-object permissions or a custom role to a user on a single resource.
    """

    model_config = ConfigDict(extra="forbid")

    subject_user_id: UUID
    resource_kind: Literal[
        "vm", "disk", "pool", "network", "ip_allocation", "security_group", "template", "image", "iso", "backup"
    ]
    resource_id: UUID
    role_id: UUID | None = None
    permissions: list[str] = Field(default_factory=list, max_length=64)


class ObjectPermissionView(BaseModel):
    """
    Stored per-object ACL assignment.
    """

    id: UUID
    project_id: UUID
    subject_user_id: UUID
    resource_kind: str
    resource_id: UUID
    role_id: UUID | None
    permissions: list[str]
    created_at_unix_ms: int

    @classmethod
    def of(cls, entry: ObjectPermission) -> ObjectPermissionView:
        """
        Build API view from an ``ObjectPermission`` ORM row.

        :param entry: stored ACL entry.
        :return: API view from an ``ObjectPermission`` ORM row.
        """
        return cls(
            id=entry.id,
            project_id=entry.project_id,
            subject_user_id=entry.subject_user_id,
            resource_kind=entry.resource_kind,
            resource_id=entry.resource_id,
            role_id=entry.role_id,
            permissions=list(entry.permissions or []),
            created_at_unix_ms=unix_ms(entry.created_at),
        )


class AuditExportRecord(BaseModel):
    """
    Normalized audit record emitted in JSON/CSV exports across compute, identity and management trails.
    """

    timestamp: str
    source: str
    actor: str
    action: str
    project_id: str | None
    details: dict[str, object]


class BillingRateUpdate(BaseModel):
    """
    Configure global or per-project unit prices in cents per resource-hour.
    """

    model_config = ConfigDict(extra="forbid")

    project_id: UUID | None = None
    currency: str = Field(default="USD", min_length=3, max_length=8)
    vcpu_hour_cents: int = Field(ge=0, le=100_000)
    memory_gib_hour_cents: int = Field(ge=0, le=100_000)
    storage_gib_hour_cents: int = Field(ge=0, le=100_000)
    backup_gib_hour_cents: int = Field(ge=0, le=100_000)


class BillingRateView(BaseModel):
    """
    Active showback billing rates.
    """

    id: UUID
    project_id: UUID | None
    currency: str
    vcpu_hour_cents: int
    memory_gib_hour_cents: int
    storage_gib_hour_cents: int
    backup_gib_hour_cents: int
    updated_at_unix_ms: int

    @classmethod
    def of(cls, rate: BillingRate) -> BillingRateView:
        """
        Build API view from ``BillingRate``.

        :param rate: billing rate row.
        :return: API view from ``BillingRate``.
        """
        return cls(
            id=rate.id,
            project_id=rate.project_id,
            currency=rate.currency,
            vcpu_hour_cents=rate.vcpu_hour_cents,
            memory_gib_hour_cents=rate.memory_gib_hour_cents,
            storage_gib_hour_cents=rate.storage_gib_hour_cents,
            backup_gib_hour_cents=rate.backup_gib_hour_cents,
            updated_at_unix_ms=unix_ms(rate.updated_at),
        )


class UsageSampleView(BaseModel):
    """
    Point-in-time metering sample for a tenant project.
    """

    id: UUID
    project_id: UUID
    sampled_at: datetime
    sampled_at_unix_ms: int
    vm_count: int
    running_vcpus: int
    memory_bytes: int
    storage_bytes: int
    snapshot_bytes: int
    backup_bytes: int

    @classmethod
    def of(cls, sample: UsageSample) -> UsageSampleView:
        """
        Build API view from ``UsageSample``.

        :param sample: metering sample row.
        :return: API view from ``UsageSample``.
        """
        return cls(
            id=sample.id,
            project_id=sample.project_id,
            sampled_at=sample.sampled_at,
            sampled_at_unix_ms=unix_ms(sample.sampled_at),
            vm_count=sample.vm_count,
            running_vcpus=sample.running_vcpus,
            memory_bytes=sample.memory_bytes,
            storage_bytes=sample.storage_bytes,
            snapshot_bytes=sample.snapshot_bytes,
            backup_bytes=sample.backup_bytes,
        )


class TenancyOverview(BaseModel):
    """
    Current project resource usage, snapshot/backup space quotas and recent metering samples.
    """

    project_id: UUID
    vm_count: int
    running_vcpus: int
    memory_bytes: int
    storage_bytes: int
    snapshot_used_bytes: int
    snapshot_quota_bytes: int
    backup_used_bytes: int
    backup_quota_bytes: int
    samples: list[UsageSampleView]


class ShowbackLineView(BaseModel):
    """
    One cost line in a project showback report.
    """

    resource: str
    quantity_hours: float
    unit: str
    rate_cents: int
    cost_cents: int


class ShowbackView(BaseModel):
    """
    Calculated showback/chargeback statement for a tenant project.
    """

    project_id: UUID
    currency: str
    window_hours: float
    total_cents: int
    lines: list[ShowbackLineView]

    @classmethod
    def of(cls, report: ShowbackReport) -> ShowbackView:
        """
        Build API view from pure domain ``ShowbackReport``.

        :param report: calculated showback report.
        :return: API view from pure domain ``ShowbackReport``.
        """
        return cls(
            project_id=report.project_id,
            currency=report.currency,
            window_hours=report.window_hours,
            total_cents=report.total_cents,
            lines=[
                ShowbackLineView(
                    resource=line.resource,
                    quantity_hours=line.quantity_hours,
                    unit=line.unit,
                    rate_cents=line.rate_cents,
                    cost_cents=line.cost_cents,
                )
                for line in report.lines
            ],
        )


class ProjectQuotasUpdate(BaseModel):
    """
    Update compute, snapshot space and backup space quotas for a project.
    """

    model_config = ConfigDict(extra="forbid")

    max_vms: int | None = Field(default=None, ge=0)
    max_vcpus: int | None = Field(default=None, ge=0)
    max_memory_bytes: int | None = Field(default=None, ge=0)
    max_snapshot_bytes: int | None = Field(default=None, ge=0)
    max_backup_bytes: int | None = Field(default=None, ge=0)
