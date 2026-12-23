"""
Typed host maintenance evacuation and patch orchestration contracts.
"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "HostEvacuateRequest",
    "HostEvacuateResult",
    "HostPatchApplySpec",
    "HostPatchInfo",
    "HostPatchResult",
]


class _HostLifecycleModel(BaseModel):
    """
    Strict base model for host lifecycle payloads.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")


class HostEvacuateRequest(_HostLifecycleModel):
    """
    Request a host agent to gracefully drain running guests before maintenance.
    """

    dry_run: bool = False
    timeout_seconds: Annotated[int, Field(ge=5, le=600)] = 60
    exclude_vm_uuids: list[UUID] = Field(default_factory=list, max_length=256)


class HostEvacuateResult(_HostLifecycleModel):
    """
    Outcome of draining running guests on a host.
    """

    drained_vms: list[UUID] = Field(default_factory=list)
    remaining_running: list[UUID] = Field(default_factory=list)
    maintenance_ready: bool


class HostPatchInfo(_HostLifecycleModel):
    """
    Observed hypervisor software stack versions and update readiness on a host.
    """

    kernel_release: str
    driver: str
    libvirt_version: int
    hypervisor_version: int
    reboot_required: bool = False


class HostPatchApplySpec(_HostLifecycleModel):
    """
    Coordinate host patch verification and staging while a node is drained.
    """

    stage: Literal["verify", "stage", "complete"] = "verify"
    notes: Annotated[str, Field(max_length=256)] = ""
    reboot_if_needed: bool = False


class HostPatchResult(_HostLifecycleModel):
    """
    Status reported back from host patch orchestration.
    """

    stage: str
    status: str
    kernel_release: str
    libvirt_version: int
    hypervisor_version: int
    reboot_required: bool
    message: str
