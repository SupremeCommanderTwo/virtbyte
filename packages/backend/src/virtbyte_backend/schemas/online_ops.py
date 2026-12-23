"""
Request schemas for online VM operations (Slice 19): hot-plug, disk resize and cloning.
"""

from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from virtbyte_backend.schemas.management import _Guarded
from virtbyte_contracts.commands import MAX_EXTRA_NICS, NicModel

__all__ = [
    "DiskResizeRequest",
    "HotPlugCpuMemRequest",
    "HotPlugDiskAttachRequest",
    "HotPlugDiskDetachRequest",
    "HotPlugNicAttachRequest",
    "HotPlugNicDetachRequest",
    "VmCloneRequest",
]


class HotPlugCpuMemRequest(_Guarded):
    """
    Request to dynamically change vCPUs and/or guest memory on a running VM.
    """

    vcpus: int | None = Field(default=None, ge=1, le=256)
    memory_mib: int | None = Field(default=None, ge=64, le=1_048_576)

    @model_validator(mode="after")
    def _at_least_one(self) -> Self:
        """
        Ensure at least one sizing field is provided.

        :raises ValueError: when both ``vcpus`` and ``memory_mib`` are ``None``.
        """
        if self.vcpus is None and self.memory_mib is None:
            raise ValueError("at least one of vcpus or memory_mib is required")

        return self


class HotPlugDiskAttachRequest(_Guarded):
    """
    Attach an existing retained disk or provision and attach a new data disk.
    """

    disk_id: UUID | None = None
    size_gib: int | None = Field(default=None, ge=1, le=4096)

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        """
        Require exactly one of ``disk_id`` or ``size_gib``.

        :raises ValueError: when neither or both are supplied.
        """
        if (self.disk_id is None) == (self.size_gib is None):
            raise ValueError("specify exactly one of disk_id or size_gib")

        return self


class HotPlugDiskDetachRequest(_Guarded):
    """
    Detach an attached non-root disk from a VM.
    """

    disk_id: UUID


class HotPlugNicAttachRequest(_Guarded):
    """
    Attach an additional virtual NIC to a VM.
    """

    model: NicModel = "virtio"
    queues: int | None = Field(default=None, ge=1, le=256)
    mtu: int | None = Field(default=None, ge=576, le=65535)
    link_state: Literal["up", "down"] = "up"
    vlan_id: int | None = Field(default=None, ge=1, le=4094)
    security_group: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class HotPlugNicDetachRequest(_Guarded):
    """
    Detach an extra virtual NIC slot from a VM.
    """

    slot: int = Field(ge=1, le=MAX_EXTRA_NICS)


class DiskResizeRequest(_Guarded):
    """
    Grow an owned VM disk online or offline.
    """

    disk_id: UUID
    new_capacity_gib: int = Field(ge=1, le=4096)


class VmCloneRequest(BaseModel):
    """
    Clone an existing managed VM into a new VM (full copy or qcow2 linked clone).
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    expected_generation: int = Field(ge=1)
    linked: bool = False
    target_pool_id: UUID | None = None
