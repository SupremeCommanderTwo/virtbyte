"""
Request and response schemas for Slice 21 storage pools, datastore browser, policies, ISOs, disk moves & OVA.
"""

from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from virtbyte_backend.models import IsoImage, ManagedStoragePool, OvaExport, StoragePolicy
from virtbyte_backend.schemas.common import unix_ms
from virtbyte_contracts.storage import (
    SAFE_NAME,
    SAFE_VOLUME_NAME,
    DiskCacheKind,
    DiskDiscardKind,
    PoolUrlPullSpec,
    StoragePoolCreateSpec,
    StoragePoolKind,
    VolumeFormatKind,
)

__all__ = [
    "CloneVolumeRequest",
    "ConfigureImageStorageRequest",
    "CreateStoragePolicyRequest",
    "CreateStoragePoolRequest",
    "CreateVolumeRequest",
    "DiskMoveRequest",
    "ImageStorageStatusView",
    "IsoAttachRequest",
    "IsoImageView",
    "IsoReserveRequest",
    "IsoUrlPullRequest",
    "ManagedStoragePoolView",
    "OvaAccepted",
    "OvaExportRequest",
    "OvaExportView",
    "OvaImportView",
    "PullPoolVolumeRequest",
    "ResizeVolumeRequest",
    "StoragePolicyView",
]


class _Strict(BaseModel):
    """
    Base model forbidding unknown request fields.
    """

    model_config = ConfigDict(extra="forbid")


class CreateStoragePoolRequest(StoragePoolCreateSpec):
    """
    Create or define a libvirt storage pool on a host node or shared across an entire cluster.
    """

    node_id: UUID | None = None
    cluster_id: UUID | None = None
    shared: bool = False

    @model_validator(mode="after")
    def _validate_target_scope(self) -> Self:
        """
        Enforce single-node vs cluster-shared NFS placement targets.

        :raises ValueError: when target node/cluster scope conflicts with ``shared`` or ``pool_type``.
        """
        if self.shared:
            if self.pool_type != "netfs":
                raise ValueError("cluster-shared pools currently require NFS (netfs) pool_type")

            if self.cluster_id is None:
                raise ValueError("cluster-shared NFS pools require cluster_id")

            return self

        if self.node_id is None:
            raise ValueError("node_id is required unless shared=True with cluster_id")

        return self


class ManagedStoragePoolView(BaseModel):
    """
    Managed storage pool definition and status on a node.
    """

    id: UUID
    node_id: UUID
    cluster_id: UUID | None = None
    libvirt_uuid: UUID | None
    name: str
    pool_type: str
    target_path: str
    shared: bool = False
    shared_key: str | None = None
    source_config: dict[str, object]
    autostart: bool
    state: str
    error: str | None = None
    created_at_unix_ms: int

    @classmethod
    def of(cls, pool: ManagedStoragePool) -> ManagedStoragePoolView:
        """
        Convert ORM model ``ManagedStoragePool`` into API view.

        :param pool: managed storage pool row.
        """
        return cls(
            id=pool.id,
            node_id=pool.node_id,
            cluster_id=pool.cluster_id,
            libvirt_uuid=pool.libvirt_uuid,
            name=pool.name,
            pool_type=pool.pool_type,
            target_path=pool.target_path,
            shared=pool.cluster_id is not None or pool.shared_key is not None,
            shared_key=pool.shared_key,
            source_config=pool.source_config,
            autostart=pool.autostart,
            state=pool.state,
            error=pool.error,
            created_at_unix_ms=unix_ms(pool.created_at),
        )


class CreateVolumeRequest(_Strict):
    """
    Create a blank volume inside a host storage pool.
    """

    name: SAFE_VOLUME_NAME
    capacity_gib: int = Field(ge=1, le=16_384)
    format: Literal["qcow2", "raw"] = "qcow2"


class CloneVolumeRequest(_Strict):
    """
    Clone an existing libvirt pool volume into the target pool (same pool or another pool on the same host).
    """

    target_volume_name: SAFE_VOLUME_NAME
    source_volume_name: SAFE_VOLUME_NAME
    source_pool_uuid: UUID | None = None
    format: VolumeFormatKind | None = None


class ResizeVolumeRequest(_Strict):
    """
    Resize an existing volume inside a host storage pool.
    """

    capacity_gib: int = Field(ge=1, le=16_384)


class CreateStoragePolicyRequest(_Strict):
    """
    Create a storage placement and tuning policy.
    """

    name: SAFE_NAME
    description: str = Field(default="", max_length=256)
    pool_types: list[StoragePoolKind] = Field(min_length=1, max_length=4)
    disk_cache: DiskCacheKind | None = None
    disk_discard: DiskDiscardKind | None = None
    read_iops_sec: int | None = Field(default=None, ge=1, le=1_000_000)
    write_iops_sec: int | None = Field(default=None, ge=1, le=1_000_000)


class StoragePolicyView(BaseModel):
    """
    Storage policy definition.
    """

    id: UUID
    name: str
    description: str
    pool_types: list[str]
    disk_cache: str | None
    disk_discard: str | None
    read_iops_sec: int | None
    write_iops_sec: int | None
    created_at_unix_ms: int

    @classmethod
    def of(cls, policy: StoragePolicy) -> StoragePolicyView:
        """
        Convert ORM model ``StoragePolicy`` into API view.

        :param policy: storage policy row.
        """
        return cls(
            id=policy.id,
            name=policy.name,
            description=policy.description,
            pool_types=list(policy.pool_types),
            disk_cache=policy.disk_cache,
            disk_discard=policy.disk_discard,
            read_iops_sec=policy.read_iops_sec,
            write_iops_sec=policy.write_iops_sec,
            created_at_unix_ms=unix_ms(policy.created_at),
        )


class IsoReserveRequest(_Strict):
    """
    Reserve an ISO image upload inside a project libvirt pool or backend library.
    """

    name: str = Field(min_length=1, max_length=128)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(gt=0, le=4 * (1 << 30))
    node_id: UUID | None = None
    pool_uuid: UUID | None = None
    volume_name: SAFE_VOLUME_NAME | None = None


class IsoImageView(BaseModel):
    """
    Project ISO library entry.
    """

    id: UUID
    project_id: UUID
    name: str
    sha256: str
    size_bytes: int
    state: str
    node_id: UUID | None = None
    pool_uuid: UUID | None = None
    volume_name: str | None = None
    storage_kind: Literal["libvirt_pool", "backend_store"] = "backend_store"
    created_at_unix_ms: int

    @classmethod
    def of(cls, iso: IsoImage) -> IsoImageView:
        """
        Convert ORM model ``IsoImage`` into API view.

        :param iso: ISO image row.
        """
        kind: Literal["libvirt_pool", "backend_store"] = (
            "libvirt_pool" if iso.pool_uuid is not None and iso.volume_name is not None else "backend_store"
        )
        return cls(
            id=iso.id,
            project_id=iso.project_id,
            name=iso.name,
            sha256=iso.sha256,
            size_bytes=iso.size_bytes,
            state=iso.state,
            node_id=iso.node_id,
            pool_uuid=iso.pool_uuid,
            volume_name=iso.volume_name,
            storage_kind=kind,
            created_at_unix_ms=unix_ms(iso.created_at),
        )


class IsoAttachRequest(_Strict):
    """
    Attach or detach a project ISO library CD-ROM on a stopped or running VM.
    """

    iso_image_id: UUID | None = None
    expected_generation: int = Field(ge=1)


class IsoUrlPullRequest(_Strict):
    """
    Download an ISO directly from an HTTP(S) URL onto a host agent's libvirt storage pool.
    """

    name: str = Field(min_length=1, max_length=128)
    source_url: str = Field(min_length=8, max_length=2048)
    node_id: UUID
    pool_uuid: UUID
    volume_name: SAFE_VOLUME_NAME | None = None
    expected_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    expected_bytes: int | None = Field(default=None, gt=0)


class PullPoolVolumeRequest(PoolUrlPullSpec):
    """
    Instruct a host agent to pull a remote HTTP(S) cloud image or ISO directly into a storage pool.
    """


class DiskMoveRequest(_Strict):
    """
    Move an owned virtual disk of a stopped VM onto another same-node storage pool.
    """

    target_pool_id: UUID
    expected_generation: int = Field(ge=1)


class OvaExportRequest(_Strict):
    """
    Start an asynchronous OVA archive export for a stopped VM.
    """

    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    expected_generation: int = Field(ge=1)


class OvaExportView(BaseModel):
    """
    Metadata and status of a VM OVA export archive.
    """

    id: UUID
    project_id: UUID
    vm_id: UUID
    node_id: UUID
    name: str
    filename: str
    state: str
    size_bytes: int | None
    sha256: str | None
    error: str | None
    created_at_unix_ms: int
    completed_at_unix_ms: int | None

    @classmethod
    def of(cls, export: OvaExport) -> OvaExportView:
        """
        Convert ORM model ``OvaExport`` into API view.

        :param export: OVA export row.
        """
        return cls(
            id=export.id,
            project_id=export.project_id,
            vm_id=export.vm_id,
            node_id=export.node_id,
            name=export.name,
            filename=export.filename,
            state=export.state,
            size_bytes=export.size_bytes,
            sha256=export.sha256,
            error=export.error,
            created_at_unix_ms=unix_ms(export.created_at),
            completed_at_unix_ms=unix_ms(export.completed_at) if export.completed_at else None,
        )


class OvaAccepted(BaseModel):
    """
    Durable task receipt returned when queueing an OVA export.
    """

    task_id: UUID
    export_id: UUID
    vm_id: UUID
    generation: int
    status: str
    replayed: bool


class OvaImportView(BaseModel):
    """
    Image version and VM template created from an imported OVA archive.
    """

    image_id: UUID
    template_id: UUID
    name: str
    vcpus: int
    memory_mib: int
    disk_gib: int
    image_state: str


class ImageStorageStatusView(BaseModel):
    """
    Availability and admin configuration metadata for libvirt pool uploads and optional backend store.
    """

    configured: bool
    source: Literal["env", "database", "unconfigured"]
    sandbox_available: bool
    running_in_container: bool = False
    pool_storage_ready: bool = False
    image_dir: str | None = None
    default_suggested_dir: str | None = None
    can_configure_in_ui: bool = False


class ConfigureImageStorageRequest(_Strict):
    """
    Configure and persist an absolute private directory path for backend image and ISO uploads.
    """

    image_dir: str = Field(min_length=2, max_length=1024)
