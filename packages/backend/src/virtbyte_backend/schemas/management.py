"""
Request and response models of the management API.
"""

from typing import Final, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from virtbyte_backend.domain.compute import hardware_sizing_refusal
from virtbyte_contracts.commands import MAX_DATA_DISKS, DeletePolicy, HardwareProfile

__all__ = [
    "CleanupRequest",
    "Configuration",
    "ConfigureRequest",
    "DeleteRequest",
    "ForceStopRequest",
    "RenameRequest",
    "_Guarded",
]

MAX_REASON: Final[int] = 1024


class _Guarded(BaseModel):
    """
    Base of the requests: strict, and guarded by the generation the caller saw.
    """

    model_config = ConfigDict(extra="forbid")

    expected_generation: int = Field(ge=1)


class RenameRequest(_Guarded):
    """
    A new label; the libvirt name does not change.
    """

    display_name: str = Field(min_length=1, max_length=128)


class ForceStopRequest(_Guarded):
    """
    Cut the power, with a reason that is kept in the audit trail.
    """

    reason: str = Field(min_length=1, max_length=MAX_REASON)


class Configuration(BaseModel):
    """
    A VM's size, hardware and optional retained disk attachment set.
    """

    vcpus: int = Field(ge=1, le=256)
    memory_mib: int = Field(ge=64, le=1_048_576)
    hardware: HardwareProfile = Field(default_factory=HardwareProfile)
    attached_disk_ids: list[UUID] | None = Field(default=None, max_length=MAX_DATA_DISKS)
    iso_image_id: UUID | None = None
    storage_policy_id: UUID | None = None

    @model_validator(mode="after")
    def _consistent_configuration(self) -> Self:
        """
        Validate hardware topology/NUMA alignment and unique attached disk IDs.

        :raises ValueError: if fields disagree.
        """
        refusal = hardware_sizing_refusal(self.vcpus, self.memory_mib, self.hardware)
        if refusal is not None:
            raise ValueError(refusal)

        has_duplicates = self.attached_disk_ids is not None and len(set(self.attached_disk_ids)) != len(
            self.attached_disk_ids
        )
        if has_duplicates:
            raise ValueError("duplicate attached_disk_ids are not allowed")

        return self


class ConfigureRequest(Configuration, _Guarded):
    """
    The full target size and hardware of a stopped VM.
    """


class DeleteRequest(_Guarded):
    """
    Delete a VM; the exact name is typed to confirm.
    """

    confirmation_name: str = Field(min_length=1, max_length=128)
    disks: DeletePolicy = DeletePolicy.RETAIN


class CleanupRequest(_Guarded):
    """
    Remove the retained disks of a deleted VM; the exact name is typed.
    """

    confirmation_name: str = Field(min_length=1, max_length=128)
