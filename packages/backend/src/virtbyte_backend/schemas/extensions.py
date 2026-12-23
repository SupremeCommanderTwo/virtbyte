"""
API request and response schemas for QEMU guest agent, PCI/USB passthrough, S3 backup targets, SSH keys, and snippets.
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

from virtbyte_backend.models import BackupTarget, CloudInitSnippet, HostDeviceReservation, NetworkPort, SshKeyVault
from virtbyte_backend.schemas.common import unix_ms

__all__ = [
    "BackupReplicateRequest",
    "BackupReplicationResult",
    "BackupTargetCreate",
    "BackupTargetView",
    "CloudInitSnippetCreate",
    "CloudInitSnippetView",
    "GuestSshInjectRequest",
    "HostDeviceAttachRequest",
    "HostDeviceDetachRequest",
    "HostDeviceView",
    "NetworkPortSecurityView",
    "NicSecurityGroupUpdate",
    "SshKeyCreate",
    "SshKeyView",
]


class HostDeviceView(BaseModel):
    """
    Discovered host PCI or USB device and its current VM reservation state.
    """

    id: UUID
    node_id: UUID
    device_name: str
    capability: str
    vendor_id: str | None
    vendor_name: str | None
    product_id: str | None
    product_name: str | None
    pci_domain: str | None
    pci_bus: str | None
    pci_slot: str | None
    pci_function: str | None
    driver: str | None
    iommu_group: int | None
    vm_id: UUID | None
    project_id: UUID | None
    detached_from_host: bool
    updated_at_unix_ms: int

    @classmethod
    def of(cls, device: HostDeviceReservation) -> HostDeviceView:
        """
        Build API view from a host device ORM model.

        :param device: host device ORM row.
        :return: API view from a host device ORM model.
        """
        return cls(
            id=device.id,
            node_id=device.node_id,
            device_name=device.device_name,
            capability=device.capability,
            vendor_id=device.vendor_id,
            vendor_name=device.vendor_name,
            product_id=device.product_id,
            product_name=device.product_name,
            pci_domain=device.pci_domain,
            pci_bus=device.pci_bus,
            pci_slot=device.pci_slot,
            pci_function=device.pci_function,
            driver=device.driver,
            iommu_group=device.iommu_group,
            vm_id=device.vm_id,
            project_id=device.project_id,
            detached_from_host=device.detached_from_host,
            updated_at_unix_ms=unix_ms(device.updated_at),
        )


class HostDeviceAttachRequest(BaseModel):
    """
    Reserve and attach a host PCI or USB device to a VM.
    """

    model_config = ConfigDict(extra="forbid")

    device_id: UUID
    managed: bool = True
    driver_name: Literal["vfio", "kvm"] = "vfio"
    detach_host_driver: bool = True


class HostDeviceDetachRequest(BaseModel):
    """
    Detach a previously reserved host device from a VM and release it.
    """

    model_config = ConfigDict(extra="forbid")

    device_id: UUID
    reattach_host_driver: bool = False


class NetworkPortSecurityView(BaseModel):
    """
    A managed VM NIC and its currently applied security group filter.
    """

    port_id: UUID
    vm_id: UUID
    network_id: UUID
    slot: int
    mac: str
    security_group_name: str | None

    @classmethod
    def of(cls, port: NetworkPort) -> NetworkPortSecurityView:
        """
        Build API view from a ``NetworkPort`` row.

        :param port: NIC port ORM row.
        :return: API view from a ``NetworkPort`` row.
        """
        return cls(
            port_id=port.id,
            vm_id=port.vm_id,
            network_id=port.network_id,
            slot=port.slot,
            mac=port.mac,
            security_group_name=port.security_group_name,
        )


class NicSecurityGroupUpdate(BaseModel):
    """
    Attach, swap, or clear the security group attached to one VM NIC.
    """

    model_config = ConfigDict(extra="forbid")

    security_group_name: str | None = Field(default=None, min_length=1, max_length=64)
    live: bool = True


class GuestSshInjectRequest(BaseModel):
    """
    Inject SSH keys from the project vault and/or literal public key strings via QEMU guest agent.
    """

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9._-]+$")
    vault_key_ids: list[UUID] = Field(default_factory=list, max_length=32)
    keys: list[str] = Field(default_factory=list, max_length=32)
    append: bool = False


class BackupTargetCreate(BaseModel):
    """
    Configure an offsite S3 or S3-compatible bucket target for encrypted backup replication.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=96)
    kind: Literal["s3", "s3-compatible"] = "s3"
    endpoint_url: HttpUrl
    bucket: str = Field(min_length=1, max_length=128)
    region: str = Field(default="us-east-1", min_length=1, max_length=64)
    prefix: str = Field(default="virtbyte/", max_length=128)
    access_key_id: str = Field(min_length=3, max_length=128)
    secret_access_key: str = Field(min_length=6, max_length=256)
    encryption_enabled: bool = True


class BackupTargetView(BaseModel):
    """
    Offsite S3 backup target metadata (secret credentials intentionally redacted).
    """

    id: UUID
    project_id: UUID
    name: str
    kind: str
    endpoint_url: str
    bucket: str
    region: str
    prefix: str
    access_key_id: str
    encryption_enabled: bool
    created_at_unix_ms: int

    @classmethod
    def of(cls, target: BackupTarget) -> BackupTargetView:
        """
        Build API view without exposing the S3 secret key.

        :param target: backup target ORM row.
        :return: API view without exposing the S3 secret key.
        """
        return cls(
            id=target.id,
            project_id=target.project_id,
            name=target.name,
            kind=target.kind,
            endpoint_url=target.endpoint_url,
            bucket=target.bucket,
            region=target.region,
            prefix=target.prefix,
            access_key_id=target.access_key_id,
            encryption_enabled=target.encryption_enabled,
            created_at_unix_ms=unix_ms(target.created_at),
        )


class BackupReplicateRequest(BaseModel):
    """
    Replicate a VM backup manifest and metadata to an S3 target with optional client-side encryption.
    """

    model_config = ConfigDict(extra="forbid")

    target_id: UUID
    encryption_passphrase: str | None = Field(default=None, min_length=8, max_length=256)


class BackupReplicationResult(BaseModel):
    """
    Outcome of uploading a replicated VM backup bundle to S3.
    """

    backup_id: UUID
    target_id: UUID
    object_key: str
    bytes_uploaded: int
    encrypted: bool
    sha256: str
    etag: str | None


class SshKeyCreate(BaseModel):
    """
    Register a reusable SSH public key in the project vault.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=96)
    public_key: str = Field(min_length=16, max_length=4096)


class SshKeyView(BaseModel):
    """
    Project SSH key entry with SHA-256 fingerprint.
    """

    id: UUID
    project_id: UUID
    name: str
    public_key: str
    fingerprint: str
    created_at_unix_ms: int

    @classmethod
    def of(cls, entry: SshKeyVault) -> SshKeyView:
        """
        Build API view from an ``SshKeyVault`` row.

        :param entry: SSH key vault ORM row.
        :return: API view from an ``SshKeyVault`` row.
        """
        return cls(
            id=entry.id,
            project_id=entry.project_id,
            name=entry.name,
            public_key=entry.public_key,
            fingerprint=entry.fingerprint,
            created_at_unix_ms=unix_ms(entry.created_at),
        )


class CloudInitSnippetCreate(BaseModel):
    """
    Save a reusable cloud-init user-data snippet in the project library.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=96)
    description: str | None = Field(default=None, max_length=256)
    user_data: str = Field(min_length=1, max_length=65536)
    packages: list[str] = Field(default_factory=list, max_length=64)
    default_username: str | None = Field(default=None, max_length=64)


class CloudInitSnippetView(BaseModel):
    """
    Reusable project cloud-init template snippet.
    """

    id: UUID
    project_id: UUID
    name: str
    description: str | None
    user_data: str
    packages: list[str]
    default_username: str | None
    created_at_unix_ms: int

    @classmethod
    def of(cls, snippet: CloudInitSnippet) -> CloudInitSnippetView:
        """
        Build API view from a ``CloudInitSnippet`` row.

        :param snippet: cloud-init snippet ORM row.
        :return: API view from a ``CloudInitSnippet`` row.
        """
        return cls(
            id=snippet.id,
            project_id=snippet.project_id,
            name=snippet.name,
            description=snippet.description,
            user_data=snippet.user_data,
            packages=list(snippet.packages or []),
            default_username=snippet.default_username,
            created_at_unix_ms=unix_ms(snippet.created_at),
        )
