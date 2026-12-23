"""
Typed storage pool, volume browser, storage policy, ISO media and OVA wire contracts.
"""

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Annotated, Final, Literal, Self
from urllib.parse import urlparse
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

__all__ = [
    "SAFE_VOLUME_NAME",
    "AgentOvaImportResult",
    "DiskIoTuneResult",
    "DiskIoTuneSpec",
    "DiskReclaimResult",
    "DiskReclaimSpec",
    "HostPoolResult",
    "IsoSource",
    "NfsVersionKind",
    "OvaExportResult",
    "OvaMetadata",
    "PoolUrlPullSpec",
    "StoragePolicySpec",
    "StoragePoolCreateSpec",
    "StoragePoolKind",
    "StorageSourceDiscoverSpec",
    "StorageSourceEntry",
    "VolumeCloneSpec",
    "VolumeCreateSpec",
    "VolumeEntry",
    "VolumeFormatKind",
    "VolumeResizeSpec",
    "VolumeUploadResult",
    "VolumeUploadSpec",
]

type StoragePoolKind = Literal["dir", "netfs", "iscsi", "logical"]
type NfsVersionKind = Literal["3", "4", "4.1", "4.2"]
type VolumeFormatKind = Literal["qcow2", "raw"]
type DiskCacheKind = Literal["none", "writeback", "writethrough", "directsync"]
type DiskDiscardKind = Literal["unmap", "ignore"]

SAFE_NAME = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
SAFE_VOLUME_NAME = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")]

DEFAULT_VOLUME_FORMAT: Final = "raw"


class _StorageModel(BaseModel):
    """
    Immutable, strict base model for storage contracts.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")


def _check_abs_posix(path: str, label: str) -> str:
    """
    Validate an absolute POSIX path without traversal segments.

    :param path: candidate path.
    :param label: human-readable field name for errors.
    :raises ValueError: if not absolute or contains ``..``.
    """
    parsed = PurePosixPath(path)
    if not path.startswith("/") or ".." in parsed.parts:
        raise ValueError(f"{label} must be a clean absolute POSIX path")
    return path


class StoragePoolCreateSpec(_StorageModel):
    """
    Typed specification for creating or reconciling a libvirt storage pool on a host.
    """

    name: SAFE_NAME
    pool_type: StoragePoolKind
    target_path: Annotated[str, Field(min_length=2, max_length=255)]
    source_host: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")] | None = None
    source_port: Annotated[int, Field(ge=1, le=65535)] | None = None
    source_path: Annotated[str, Field(min_length=1, max_length=255)] | None = None
    source_name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._+-]{1,128}$")] | None = None
    source_devices: Annotated[list[str], Field(max_length=16)] = Field(default_factory=list)
    pool_uuid: UUID | None = None
    nfs_version: NfsVersionKind | None = None
    autostart: bool = True
    build_pool: bool = True

    @model_validator(mode="after")
    def _validate_pool_fields(self) -> Self:
        """
        Enforce safe paths and required source options per pool backend type.

        :raises ValueError: when fields conflict or omit required source data.
        """
        _check_abs_posix(self.target_path, "target_path")
        for device in self.source_devices:
            _check_abs_posix(device, "source_devices")

        if self.pool_type == "netfs":
            if not self.source_host or not self.source_path:
                raise ValueError("NFS pools require source_host and source_path")
            _check_abs_posix(self.source_path, "source_path")
        elif self.pool_type == "iscsi":
            if not self.source_host or not self.source_path:
                raise ValueError("iSCSI pools require source_host and source_path (target IQN)")
        elif self.pool_type == "logical" and not self.source_name:
            raise ValueError("LVM logical pools require source_name (volume group)")
        return self


class HostPoolResult(_StorageModel):
    """
    Observed libvirt storage pool state returned after creation or refresh.
    """

    uuid: UUID
    name: str
    pool_type: str
    target_path: str | None
    state: str
    capacity_bytes: Annotated[int, Field(ge=0)]
    allocation_bytes: Annotated[int, Field(ge=0)]
    available_bytes: Annotated[int, Field(ge=0)]


class VolumeEntry(_StorageModel):
    """
    One storage volume discovered inside a host pool.
    """

    name: str
    path: str | None = None
    volume_type: str | None = None
    format: str | None = None
    capacity_bytes: Annotated[int, Field(ge=0)]
    allocation_bytes: Annotated[int, Field(ge=0)]


class VolumeCreateSpec(_StorageModel):
    """
    Create a blank volume inside an active storage pool.
    """

    name: SAFE_VOLUME_NAME
    capacity_bytes: Annotated[int, Field(gt=0, le=16 * (1 << 40))]
    format: VolumeFormatKind = "qcow2"


class VolumeCloneSpec(_StorageModel):
    """
    Clone an existing libvirt storage pool volume inside the same pool or another pool on the host.
    """

    target_volume_name: SAFE_VOLUME_NAME
    source_volume_name: SAFE_VOLUME_NAME
    source_pool_uuid: UUID | None = None
    format: VolumeFormatKind | None = None


class VolumeResizeSpec(_StorageModel):
    """
    Resize an existing volume inside a host storage pool.
    """

    capacity_bytes: Annotated[int, Field(gt=0, le=16 * (1 << 40))]


@dataclass(frozen=True, slots=True)
class VolumeUploadSpec:
    """
    Destination and HTTP metadata of a storage-volume upload.
    """

    pool_uuid: UUID
    volume_name: str
    declared_length: int
    fmt: VolumeFormatKind = "raw"
    expected_sha256: str | None = None
    validate_image: bool = False


class VolumeUploadResult(_StorageModel):
    """
    Confirmed libvirt storage pool volume after streaming upload and optional image validation.
    """

    volume: VolumeEntry
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    file_bytes: Annotated[int, Field(gt=0)]
    virtual_bytes: Annotated[int, Field(ge=0)]
    source_format: VolumeFormatKind


class PoolUrlPullSpec(_StorageModel):
    """
    Instruct a host agent to download an HTTP(S) cloud image or ISO directly into a storage pool volume.
    """

    source_url: Annotated[str, StringConstraints(min_length=8, max_length=2048)]
    volume_name: SAFE_VOLUME_NAME
    media_kind: Literal["iso", "image"] = "image"
    expected_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None
    expected_bytes: Annotated[int, Field(gt=0)] | None = None

    @model_validator(mode="after")
    def _validate_url(self) -> Self:
        """
        Require a well-formed HTTP or HTTPS source URL with a non-empty hostname.

        :raises ValueError: when scheme or hostname is unsupported.
        """
        parsed = urlparse(self.source_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("source_url must be a valid http:// or https:// URL")

        return self


class AgentOvaImportResult(_StorageModel):
    """
    Confirmed OVA disk import stored directly inside a host agent libvirt storage pool.
    """

    vm_name: str
    vcpus: Annotated[int, Field(ge=1, le=256)]
    memory_mib: Annotated[int, Field(ge=64, le=1_048_576)]
    disk_filename: str
    upload: VolumeUploadResult


class StoragePolicySpec(_StorageModel):
    """
    Pure storage policy specification used for pool compatibility checks.
    """

    name: SAFE_NAME
    pool_types: Annotated[list[StoragePoolKind], Field(min_length=1, max_length=4)]
    disk_cache: DiskCacheKind | None = None
    disk_discard: DiskDiscardKind | None = None
    read_iops_sec: Annotated[int, Field(ge=1, le=1_000_000)] | None = None
    write_iops_sec: Annotated[int, Field(ge=1, le=1_000_000)] | None = None


class IsoSource(_StorageModel):
    """
    Verified ISO image artifact mounted as a read-only guest CD-ROM.
    """

    iso_id: UUID
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    file_bytes: Annotated[int, Field(gt=0)]
    pool_uuid: UUID | None = None
    volume_name: SAFE_VOLUME_NAME | None = None


class OvaMetadata(_StorageModel):
    """
    Parsed metadata extracted from an uploaded OVA archive and its OVF descriptor.
    """

    name: str
    vcpus: Annotated[int, Field(ge=1, le=256)]
    memory_mib: Annotated[int, Field(ge=64, le=1_048_576)]
    disk_filename: str
    disk_virtual_bytes: Annotated[int, Field(gt=0)]
    checksums: dict[str, str] = Field(default_factory=dict)


class OvaExportResult(_StorageModel):
    """
    Summary of a completed VM OVA export archive stored on a host agent.
    """

    export_id: UUID
    vm_id: UUID
    filename: str
    total_bytes: Annotated[int, Field(ge=0)]
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class StorageSourceDiscoverSpec(_StorageModel):
    """
    Request to discover available backend storage sources (NFS, iSCSI, LVM) on a host.
    """

    pool_type: StoragePoolKind
    source_host: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")] | None = None
    source_port: Annotated[int, Field(ge=1, le=65535)] | None = None


class StorageSourceEntry(_StorageModel):
    """
    A discovered storage export, iSCSI IQN, or LVM volume group candidate.
    """

    pool_type: StoragePoolKind
    source_host: str | None = None
    source_path: str | None = None
    source_name: str | None = None
    devices: list[str] = Field(default_factory=list)
    summary: str


class DiskIoTuneSpec(_StorageModel):
    """
    Live or persistent per-disk I/O QoS limits pushed to libvirt.
    """

    libvirt_uuid: UUID
    device_target: Annotated[str, StringConstraints(pattern=r"^(vd|sd|hd)[a-z]{1,4}$")]
    read_iops_sec: Annotated[int, Field(ge=0, le=1_000_000)] = 0
    write_iops_sec: Annotated[int, Field(ge=0, le=1_000_000)] = 0
    read_bytes_sec: Annotated[int, Field(ge=0, le=10_000_000_000)] = 0
    write_bytes_sec: Annotated[int, Field(ge=0, le=10_000_000_000)] = 0
    live: bool = False


class DiskIoTuneResult(_StorageModel):
    """
    Confirmed per-disk I/O QoS parameters after applying limits on the host.
    """

    device_target: str
    read_iops_sec: int
    write_iops_sec: int
    read_bytes_sec: int
    write_bytes_sec: int
    applied_live: bool


class DiskReclaimSpec(_StorageModel):
    """
    Trigger TRIM / UNMAP space reclamation inside a running domain's filesystems.
    """

    libvirt_uuid: UUID
    mount_point: Annotated[str, Field(min_length=1, max_length=255)] | None = None
    minimum_bytes: Annotated[int, Field(ge=0)] = 0


class DiskReclaimResult(_StorageModel):
    """
    Confirmation returned after running filesystem TRIM / discard on a guest.
    """

    libvirt_uuid: UUID
    mount_point: str | None
    trimmed: bool
    detail: str
