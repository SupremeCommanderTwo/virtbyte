"""
Request and response models of the provisioning API.
"""

from enum import StrEnum
from typing import Annotated, Final, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from virtbyte_backend.models.projections import DiskRecord
from virtbyte_backend.schemas.common import unix_ms
from virtbyte_backend.schemas.pagination import ForwardPage, Identified
from virtbyte_backend.schemas.templates import TemplateView
from virtbyte_contracts.commands import MAX_DATA_DISKS, CloudInitSpec, DataDiskSpec, HardwareProfile

__all__ = [
    "CandidatePair",
    "DiskPage",
    "DiskState",
    "DiskView",
    "PlacementPreflightRequest",
    "ProvisionRequest",
    "ScheduleRequest",
    "VmSpec",
    "_Source",
]

MAX_CANDIDATES: Final[int] = 16


class DiskState(StrEnum):
    """
    Where a disk is in its life.
    """

    RESERVED = "RESERVED"
    READY = "READY"
    RECOVERY_REQUIRED = "RECOVERY_REQUIRED"
    RETAINED = "RETAINED"
    RELEASED = "RELEASED"


class DiskView(Identified):
    """
    A reserved, realized, retained or attached virtual disk.
    """

    vm_id: UUID
    origin_vm_id: UUID
    pool_id: UUID
    volume_name: str
    role: str
    slot: int
    attachment_epoch: int
    capacity_bytes: int
    image_version_id: UUID | None
    state: DiskState
    vm_name: str
    vm_deleted: bool
    # The generation a cleanup of this VM's retained disks must quote.
    vm_generation: int
    attached_vm_id: UUID | None = None
    attached_slot: int | None = None
    attachment_state: str | None = None
    cleanup_retired: bool = False
    retention_verified: bool = False
    created_at_unix_ms: int
    owner_user_id: UUID | None = None
    owner_display_name: str | None = None
    storage_policy_id: UUID | None = None
    read_iops_sec: int | None = None
    write_iops_sec: int | None = None
    read_bytes_sec: int | None = None
    write_bytes_sec: int | None = None
    thin_provisioned: bool = True

    @classmethod
    def of(
        cls,
        record: DiskRecord,
        *,
        owner_display_name: str | None = None,
    ) -> DiskView:
        """
        Build the API view of a disk.

        :param record: disk, owning VM and retention ledger facts.
        :param owner_display_name: optional resolved owner display name.
        :return: The API view of a disk.
        """
        disk, vm, active_attachment = record.disk, record.vm, record.active_attachment
        return cls(
            id=disk.id,
            vm_id=disk.vm_id,
            origin_vm_id=disk.origin_vm_id,
            pool_id=disk.pool_id,
            volume_name=disk.volume_name,
            role=disk.role,
            slot=disk.slot,
            attachment_epoch=disk.attachment_epoch,
            capacity_bytes=disk.capacity_bytes,
            image_version_id=disk.image_version_id,
            state=DiskState(disk.state),
            vm_name=vm.display_name or vm.name,
            vm_deleted=vm.deleted_at is not None,
            vm_generation=vm.generation,
            attached_vm_id=active_attachment.vm_id if active_attachment is not None else None,
            attached_slot=active_attachment.slot if active_attachment is not None else None,
            attachment_state=active_attachment.state if active_attachment is not None else None,
            cleanup_retired=record.cleanup_retired,
            retention_verified=record.retention_verified,
            created_at_unix_ms=unix_ms(disk.created_at),
            owner_user_id=disk.owner_user_id if disk.owner_user_id is not None else vm.owner_user_id,
            owner_display_name=owner_display_name,
            storage_policy_id=disk.storage_policy_id if disk.storage_policy_id is not None else vm.storage_policy_id,
            read_iops_sec=disk.read_iops_sec,
            write_iops_sec=disk.write_iops_sec,
            read_bytes_sec=disk.read_bytes_sec,
            write_bytes_sec=disk.write_bytes_sec,
            thin_provisioned=disk.thin_provisioned,
        )


class DiskPage(ForwardPage[DiskView]):
    """
    A page of disks.
    """


class VmSpec(BaseModel):
    """
    The VM to place, after a template's defaults are applied.
    """

    model_config = ConfigDict(frozen=True)

    name: str
    vcpus: int
    memory_mib: int
    disk_gib: int
    image_version_id: UUID | None
    linked_clone: bool = False
    cloud_init: CloudInitSpec | None = None
    data_disk_gib: tuple[int, ...] = ()
    attached_disk_ids: tuple[UUID, ...] = ()
    hardware: HardwareProfile = Field(default_factory=HardwareProfile)
    storage_policy_id: UUID | None = None
    iso_image_id: UUID | None = None


class _Source(BaseModel):
    """
    What the VM's size and boot disk come from.
    """

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
    vcpus: int | None = Field(default=None, ge=1, le=256)
    memory_mib: int | None = Field(default=None, ge=64, le=1_048_576)
    disk_gib: int | None = Field(default=None, ge=1, le=1024)
    image_version_id: UUID | None = None
    linked_clone: bool = False
    template_id: UUID | None = None
    cloud_init: CloudInitSpec | None = None
    customization_spec_id: UUID | None = None
    hardware: HardwareProfile = Field(default_factory=HardwareProfile)
    data_disks: list[DataDiskSpec] = Field(default_factory=list, max_length=MAX_DATA_DISKS)
    attached_disk_ids: list[UUID] = Field(default_factory=list, max_length=MAX_DATA_DISKS)
    storage_policy_id: UUID | None = None
    iso_image_id: UUID | None = None
    # Use the sizes in this request instead of the template's.
    override_template_sizes: bool = False
    # Use ``hardware`` from this request instead of the template's default profile.
    override_template_hardware: bool = False

    def new_vm(self, template: TemplateView | None, *, cloud_init: CloudInitSpec | None = None) -> VmSpec:
        """
        Return the VM to place, filling sizes, image and hardware from the template if present.

        :param template: the template the request names, or ``None``.
        :param cloud_init: optional pre-rendered cloud-init configuration (e.g. from customization spec).
        :return: The VM to place, filling sizes, image and hardware from the template if present.
        """
        resolved_cloud_init = cloud_init if cloud_init is not None else self.cloud_init
        data_disks = tuple(disk.size_gib for disk in self.data_disks)
        attached = tuple(self.attached_disk_ids)
        if template is None:
            return VmSpec(
                name=self.name,
                vcpus=self.vcpus or 0,
                memory_mib=self.memory_mib or 0,
                disk_gib=self.disk_gib or 0,
                image_version_id=self.image_version_id,
                linked_clone=self.linked_clone,
                cloud_init=resolved_cloud_init,
                data_disk_gib=data_disks,
                attached_disk_ids=attached,
                hardware=self.hardware,
                storage_policy_id=self.storage_policy_id,
                iso_image_id=self.iso_image_id,
            )

        own_sizes = self.override_template_sizes
        hardware = self.hardware if self.override_template_hardware else template.hardware
        return VmSpec(
            name=self.name,
            vcpus=(self.vcpus if own_sizes else None) or template.vcpus,
            memory_mib=(self.memory_mib if own_sizes else None) or template.memory_mib,
            disk_gib=(self.disk_gib if own_sizes else None) or template.disk_gib,
            image_version_id=template.image_version_id,
            linked_clone=self.linked_clone,
            cloud_init=resolved_cloud_init,
            data_disk_gib=data_disks,
            attached_disk_ids=attached,
            hardware=hardware,
            storage_policy_id=self.storage_policy_id,
            iso_image_id=self.iso_image_id,
        )

    @model_validator(mode="after")
    def _sizes_and_source(self) -> Self:
        """
        Require valid source, sizing, and disk attachment counts.

        :raises ValueError: if the combination is invalid.
        """
        if self.image_version_id and self.template_id:
            raise ValueError("give an image or a template, not both")

        if self.cloud_init is not None and self.customization_spec_id is not None:
            raise ValueError("give cloud_init or customization_spec_id, not both")

        if len(set(self.attached_disk_ids)) != len(self.attached_disk_ids):
            raise ValueError("duplicate attached_disk_ids are not allowed")

        if len(self.data_disks) + len(self.attached_disk_ids) > MAX_DATA_DISKS:
            raise ValueError(f"data_disks and attached_disk_ids combined must not exceed {MAX_DATA_DISKS}")

        sized = None not in (self.vcpus, self.memory_mib, self.disk_gib)
        template_sized = bool(self.template_id and not self.override_template_sizes)
        if not sized and not template_sized:
            raise ValueError("vcpus, memory_mib and disk_gib are required")

        return self


class ProvisionRequest(_Source):
    """
    Provision on exactly this pool and network.
    """

    storage_pool_id: UUID
    network_id: UUID


class CandidatePair(BaseModel):
    """
    An acceptable pool and network on one node; candidates compare and hash by value.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    storage_pool_id: UUID
    network_id: UUID


class ScheduleRequest(_Source):
    """
    Provision on the best of these pairs.
    """

    candidates: list[CandidatePair] = Field(min_length=1, max_length=MAX_CANDIDATES)


class PlacementPreflightRequest(_Source):
    """
    Validate provisioning headroom, quotas, images, and candidates without creating a VM or task.
    """

    candidates: list[CandidatePair] = Field(default_factory=list, max_length=MAX_CANDIDATES)
