"""
HTTP request and response models for Content Libraries and OS Customization Specifications.
"""

from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from virtbyte_backend.models import ContentLibrary, ContentLibraryItem, CustomizationSpec
from virtbyte_backend.schemas.common import unix_ms
from virtbyte_contracts.commands import CloudInitSpec
from virtbyte_contracts.storage import SAFE_VOLUME_NAME

__all__ = [
    "ContentLibraryCreate",
    "ContentLibraryItemCreate",
    "ContentLibraryItemView",
    "ContentLibrarySyncRequest",
    "ContentLibrarySyncResult",
    "ContentLibraryView",
    "CustomizationRenderPreview",
    "CustomizationRenderRequest",
    "CustomizationSpecCreate",
    "CustomizationSpecUpdate",
    "CustomizationSpecView",
    "LibraryImportRequest",
    "LibraryImportResult",
]

MAX_IMPORT_BYTES: Final[int] = 1 << 30

DEFAULT_OF_ITEM_COUNT: Final = 0


class _LibraryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ContentLibraryCreate(_LibraryBody):
    """
    Create a local or subscribed project Content Library.
    """

    name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
    library_type: Literal["local", "subscribed"] = "local"
    subscription_url: Annotated[str, StringConstraints(max_length=512)] | None = None
    auto_sync: bool = False
    sync_interval_minutes: int = Field(default=60, ge=5, le=10_080)
    description: Annotated[str, StringConstraints(max_length=256)] = ""

    @model_validator(mode="after")
    def _subscription_matches_type(self) -> Self:
        """
        Require ``subscription_url`` iff ``library_type == 'subscribed'``.

        :raises ValueError: when subscription settings conflict with ``library_type``.
        """
        if self.library_type == "subscribed" and not self.subscription_url:
            raise ValueError("subscribed content libraries require subscription_url")

        if self.library_type == "local" and self.subscription_url is not None:
            raise ValueError("local content libraries cannot set subscription_url")

        return self


class ContentLibraryView(BaseModel):
    """
    API view of a Content Library.
    """

    id: UUID
    project_id: UUID
    name: str
    library_type: Literal["local", "subscribed"]
    subscription_url: str | None = None
    auto_sync: bool
    sync_interval_minutes: int
    sync_status: str
    sync_error: str | None = None
    last_synced_unix_ms: int | None = None
    description: str
    item_count: int = 0
    created_at_unix_ms: int

    @classmethod
    def of(cls, row: ContentLibrary, *, item_count: int = DEFAULT_OF_ITEM_COUNT) -> ContentLibraryView:
        """
        Convert a ``ContentLibrary`` ORM row into an API view.

        :param row: content library ORM row.
        :param item_count: number of items currently cataloged in this library.
        """
        lib_type: Literal["local", "subscribed"] = "subscribed" if row.library_type == "subscribed" else "local"
        return cls(
            id=row.id,
            project_id=row.project_id,
            name=row.name,
            library_type=lib_type,
            subscription_url=row.subscription_url,
            auto_sync=row.auto_sync,
            sync_interval_minutes=row.sync_interval_minutes,
            sync_status=row.sync_status,
            sync_error=row.sync_error,
            last_synced_unix_ms=unix_ms(row.last_synced_at) if row.last_synced_at else None,
            description=row.description,
            item_count=item_count,
            created_at_unix_ms=unix_ms(row.created_at),
        )


class ContentLibraryItemCreate(_LibraryBody):
    """
    Add a catalog entry to a local Content Library.
    """

    name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")]
    item_type: Literal["qcow2", "raw", "iso"] = "qcow2"
    version: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")] = "1.0"
    os_family: Annotated[str, StringConstraints(min_length=1, max_length=32)] | None = None
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    file_bytes: Annotated[int, Field(gt=0, le=MAX_IMPORT_BYTES)]
    virtual_bytes: Annotated[int, Field(gt=0, le=128 * (1 << 30))] | None = None
    source_url: Annotated[str, StringConstraints(max_length=512)] | None = None


class ContentLibraryItemView(BaseModel):
    """
    API view of a catalog entry inside a Content Library.
    """

    id: UUID
    library_id: UUID
    project_id: UUID
    name: str
    item_type: Literal["qcow2", "raw", "iso"]
    version: str
    os_family: str | None = None
    sha256: str
    file_bytes: int
    virtual_bytes: int | None = None
    source_url: str | None = None
    cached_image_id: UUID | None = None
    cached_iso_id: UUID | None = None
    checksum_verified: bool
    created_at_unix_ms: int

    @classmethod
    def of(cls, row: ContentLibraryItem) -> ContentLibraryItemView:
        """
        Convert a ``ContentLibraryItem`` ORM row into an API view.

        :param row: catalog item ORM row.
        """
        kind: Literal["qcow2", "raw", "iso"] = "qcow2"
        if row.item_type == "iso":
            kind = "iso"
        elif row.item_type == "raw":
            kind = "raw"

        return cls(
            id=row.id,
            library_id=row.library_id,
            project_id=row.project_id,
            name=row.name,
            item_type=kind,
            version=row.version,
            os_family=row.os_family,
            sha256=row.sha256,
            file_bytes=row.file_bytes,
            virtual_bytes=row.virtual_bytes,
            source_url=row.source_url,
            cached_image_id=row.cached_image_id,
            cached_iso_id=row.cached_iso_id,
            checksum_verified=row.checksum_verified,
            created_at_unix_ms=unix_ms(row.created_at),
        )


class ContentLibrarySyncRequest(_LibraryBody):
    """
    Trigger remote subscription sync or apply an inline catalog manifest for air-gapped libraries.
    """

    items: list[ContentLibraryItemCreate] | None = Field(default=None, max_length=128)


class ContentLibrarySyncResult(BaseModel):
    """
    Summary of a Content Library catalog synchronization run.
    """

    library: ContentLibraryView
    added_count: int
    updated_count: int


class LibraryImportRequest(_LibraryBody):
    """
    Import or publish a Content Library item into the project's READY image or ISO catalog.
    """

    target_name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")] | None = None
    download_from_source: bool = False
    node_id: UUID | None = None
    pool_uuid: UUID | None = None
    volume_name: SAFE_VOLUME_NAME | None = None

    @model_validator(mode="after")
    def _validate_pool_target(self) -> Self:
        """
        Require ``node_id`` and ``pool_uuid`` together when targeting a libvirt storage pool.

        :raises ValueError: when only one of ``node_id`` or ``pool_uuid`` is supplied.
        """
        if (self.node_id is None) != (self.pool_uuid is None):
            raise ValueError("node_id and pool_uuid must be provided together")

        return self


class LibraryImportResult(BaseModel):
    """
    Outcome of materializing a Content Library item into project images or ISOs.
    """

    item: ContentLibraryItemView
    target_kind: Literal["image", "iso"]
    target_id: UUID
    verified_download: bool


class CustomizationSpecCreate(_LibraryBody):
    """
    Create a reusable guest OS Customization Specification.
    """

    name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
    os_family: Literal["linux", "windows"] = "linux"
    hostname_pattern: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9{}_.-]{1,63}$")] = "{name}"
    username: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")] = "ubuntu"
    ssh_authorized_keys: list[str] = Field(default_factory=list, max_length=8)
    timezone: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_/+.-]{1,64}$")] | None = None
    dns_domain: Annotated[str, StringConstraints(pattern=r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")] | None = None
    ntp_servers: list[Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9.:_-]{0,127}$")]] = Field(
        default_factory=list, max_length=4
    )
    dhcp4: bool = True
    ipv4_cidr: str | None = None
    gateway4: str | None = None
    nameservers: list[str] = Field(default_factory=list, max_length=3)
    packages: list[Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9.+_-]{1,64}$")]] = Field(
        default_factory=list, max_length=16
    )
    description: Annotated[str, StringConstraints(max_length=256)] = ""


class CustomizationSpecUpdate(_LibraryBody):
    """
    Update mutable settings on an existing OS Customization Specification.
    """

    hostname_pattern: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9{}_.-]{1,63}$")] | None = None
    username: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")] | None = None
    ssh_authorized_keys: list[str] | None = Field(default=None, max_length=8)
    timezone: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_/+.-]{1,64}$")] | None = None
    dns_domain: Annotated[str, StringConstraints(pattern=r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")] | None = None
    ntp_servers: list[Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9.:_-]{0,127}$")]] | None = Field(
        default=None, max_length=4
    )
    dhcp4: bool | None = None
    ipv4_cidr: str | None = None
    gateway4: str | None = None
    nameservers: list[str] | None = Field(default=None, max_length=3)
    packages: list[Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9.+_-]{1,64}$")]] | None = Field(
        default=None, max_length=16
    )
    description: Annotated[str, StringConstraints(max_length=256)] | None = None


class CustomizationSpecView(BaseModel):
    """
    API representation of a saved OS Customization Specification.
    """

    id: UUID
    project_id: UUID
    name: str
    os_family: Literal["linux", "windows"]
    hostname_pattern: str
    username: str
    ssh_authorized_keys: list[str]
    timezone: str | None = None
    dns_domain: str | None = None
    ntp_servers: list[str]
    dhcp4: bool
    ipv4_cidr: str | None = None
    gateway4: str | None = None
    nameservers: list[str]
    packages: list[str]
    description: str
    created_at_unix_ms: int
    updated_at_unix_ms: int

    @classmethod
    def of(cls, row: CustomizationSpec) -> CustomizationSpecView:
        """
        Convert a ``CustomizationSpec`` ORM row into an API view.

        :param row: customization specification ORM row.
        """
        os_fam: Literal["linux", "windows"] = "windows" if row.os_family == "windows" else "linux"
        return cls(
            id=row.id,
            project_id=row.project_id,
            name=row.name,
            os_family=os_fam,
            hostname_pattern=row.hostname_pattern,
            username=row.username,
            ssh_authorized_keys=list(row.ssh_authorized_keys or []),
            timezone=row.timezone,
            dns_domain=row.dns_domain,
            ntp_servers=list(row.ntp_servers or []),
            dhcp4=row.dhcp4,
            ipv4_cidr=row.ipv4_cidr,
            gateway4=row.gateway4,
            nameservers=list(row.nameservers or []),
            packages=list(row.packages or []),
            description=row.description,
            created_at_unix_ms=unix_ms(row.created_at),
            updated_at_unix_ms=unix_ms(row.updated_at),
        )


class CustomizationRenderRequest(_LibraryBody):
    """
    Preview rendering a customization specification against a sample VM name.
    """

    vm_name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")] = "web-01"


class CustomizationRenderPreview(BaseModel):
    """
    Rendered typed ``CloudInitSpec`` output for previewing an OS Customization Specification.
    """

    spec_id: UUID
    vm_name: str
    cloud_init: CloudInitSpec
