"""
Pydantic v2 API schemas for KMS keys, disk encryption bindings, and multi-site control-plane federation.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.models import DiskEncryptionBinding, FederationSite, KmsKey

__all__ = [
    "DiskEncryptionBindRequest",
    "DiskEncryptionBindingView",
    "FederationHeartbeatRequest",
    "FederationQuorumSummaryView",
    "FederationSiteCreate",
    "FederationSiteUpdate",
    "FederationSiteView",
    "KmsKeyCreate",
    "KmsKeyView",
    "KmsSecretPushResult",
]

type KmsProvider = Literal["local_kms", "kmip", "vault"]
type EncryptionFormat = Literal["qcow", "luks", "luks2"]
type SiteRole = Literal["primary", "secondary", "witness"]
type SiteStatus = Literal["ONLINE", "DEGRADED", "OFFLINE", "STANDBY"]


class _Strict(BaseModel):
    """
    Base API model rejecting unknown fields.
    """

    model_config = ConfigDict(extra="forbid")


class KmsKeyCreate(_Strict):
    """
    Create payload for a KMS data encryption key backed by AES-256-GCM envelope wrapping.
    """

    project_id: UUID | None = None
    name: str = Field(min_length=1, max_length=128)
    provider: KmsProvider = "local_kms"
    key_alias: str = Field(min_length=1, max_length=128)
    cipher: str = Field(default="aes-256-xts", min_length=3, max_length=64)


class KmsKeyView(BaseModel):
    """
    Serialized KMS key view (never exposes plaintext or wrapped key material).
    """

    id: UUID
    project_id: UUID | None
    name: str
    provider: str
    key_alias: str
    cipher: str
    key_fingerprint: str
    libvirt_secret_uuid: UUID
    active: bool
    created_at: datetime
    rotated_at: datetime | None

    @classmethod
    def of(cls, key: KmsKey) -> KmsKeyView:
        """
        Build ``KmsKeyView`` from ORM entity without exposing key material.

        :param key: ORM KMS key row.
        :return: ``KmsKeyView`` from ORM entity without exposing key material.
        """
        return cls(
            id=key.id,
            project_id=key.project_id,
            name=key.name,
            provider=key.provider,
            key_alias=key.key_alias,
            cipher=key.cipher,
            key_fingerprint=key.key_fingerprint,
            libvirt_secret_uuid=key.libvirt_secret_uuid,
            active=key.active,
            created_at=key.created_at,
            rotated_at=key.rotated_at,
        )


class KmsSecretPushResult(BaseModel):
    """
    Result of pushing a KMS libvirt volume encryption secret to cluster host agents.
    """

    key_id: UUID
    libvirt_secret_uuid: UUID
    pushed_nodes: int
    failed_nodes: int
    errors: list[str]


class DiskEncryptionBindRequest(_Strict):
    """
    Attach a virtual disk to a KMS encryption key and optionally sync secrets across hosts.
    """

    kms_key_id: UUID
    format: EncryptionFormat = "luks"
    push_secrets_to_hosts: bool = True


class DiskEncryptionBindingView(BaseModel):
    """
    Serialized view of a disk-to-KMS encryption key binding.
    """

    id: UUID
    project_id: UUID
    disk_id: UUID
    kms_key_id: UUID
    format: str
    cipher: str
    synced_nodes: int
    created_at: datetime

    @classmethod
    def of(cls, row: DiskEncryptionBinding) -> DiskEncryptionBindingView:
        """
        Build ``DiskEncryptionBindingView`` from ORM entity.

        :param row: binding ORM row.
        :return: ``DiskEncryptionBindingView`` from ORM entity.
        """
        return cls(
            id=row.id,
            project_id=row.project_id,
            disk_id=row.disk_id,
            kms_key_id=row.kms_key_id,
            format=row.format,
            cipher=row.cipher,
            synced_nodes=row.synced_nodes,
            created_at=row.created_at,
        )


class FederationSiteCreate(_Strict):
    """
    Register a primary, secondary, or witness control-plane site in federation.
    """

    name: str = Field(min_length=1, max_length=128)
    role: SiteRole = "secondary"
    region: str = Field(min_length=1, max_length=64)
    api_url: str = Field(min_length=8, max_length=256)
    is_self: bool = False


class FederationSiteUpdate(_Strict):
    """
    Update role, region, endpoint URL, or status of a federation site.
    """

    role: SiteRole | None = None
    region: str | None = Field(default=None, min_length=1, max_length=64)
    api_url: str | None = Field(default=None, min_length=8, max_length=256)
    status: SiteStatus | None = None


class FederationHeartbeatRequest(_Strict):
    """
    Heartbeat report pushed by/for a federated peer control-plane site.
    """

    status: SiteStatus = "ONLINE"
    sync_lag_seconds: int = Field(default=0, ge=0, le=86400)
    cluster_count: int | None = Field(default=None, ge=0, le=10000)
    vm_count: int | None = Field(default=None, ge=0, le=1_000_000)


class FederationSiteView(BaseModel):
    """
    Serialized federation peer site view.
    """

    id: UUID
    name: str
    role: str
    region: str
    api_url: str
    is_self: bool
    status: str
    sync_lag_seconds: int
    cluster_count: int
    vm_count: int
    last_heartbeat_at: datetime | None
    created_at: datetime

    @classmethod
    def of(cls, site: FederationSite) -> FederationSiteView:
        """
        Build ``FederationSiteView`` from ORM entity.

        :param site: federation site ORM row.
        :return: ``FederationSiteView`` from ORM entity.
        """
        return cls(
            id=site.id,
            name=site.name,
            role=site.role,
            region=site.region,
            api_url=site.api_url,
            is_self=site.is_self,
            status=site.status,
            sync_lag_seconds=site.sync_lag_seconds,
            cluster_count=site.cluster_count,
            vm_count=site.vm_count,
            last_heartbeat_at=site.last_heartbeat_at,
            created_at=site.created_at,
        )


class FederationQuorumSummaryView(BaseModel):
    """
    Cluster-wide federation quorum and cross-site resource rollup.
    """

    total_sites: int
    online_sites: int
    primary_online: int
    witness_online: int
    has_quorum: bool
    healthy_replication: bool
    total_clusters: int
    total_vms: int
    verdict: str
    sites: list[FederationSiteView]
