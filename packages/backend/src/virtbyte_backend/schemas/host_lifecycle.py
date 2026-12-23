"""
Request and response models for host lifecycle operations (evacuation & patch orchestration).
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.models import HostPatchRun
from virtbyte_backend.schemas.common import unix_ms
from virtbyte_contracts.host_lifecycle import HostPatchInfo

__all__ = [
    "HostEvacuateBody",
    "HostEvacuateView",
    "HostEvacuationMoveView",
    "HostPatchApplyBody",
    "HostPatchCheckView",
    "HostPatchRunView",
]


class HostEvacuateBody(BaseModel):
    """
    Request to drain running guests on a host node prior to or during maintenance.
    """

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=512)
    expected_version: int = Field(ge=0)
    timeout_seconds: int = Field(default=60, ge=5, le=600)
    dry_run: bool = False
    exclude_vm_uuids: list[UUID] = Field(default_factory=list, max_length=256)
    strategy: Literal["auto", "migrate", "shutdown"] = "auto"


class HostEvacuationMoveView(BaseModel):
    """
    One live-migration move planned or queued during host maintenance evacuation.
    """

    vm_id: UUID
    vm_name: str
    target_node_id: UUID | None = None
    target_node_name: str | None = None
    task_id: UUID | None = None
    status: Literal["planned", "queued", "failed", "unplaced"]


class HostEvacuateView(BaseModel):
    """
    Result of entering maintenance, migrating eligible guests, and draining remaining domains on a node.
    """

    node_id: UUID
    maintenance: bool
    drained_vms: list[UUID]
    remaining_running: list[UUID]
    maintenance_ready: bool
    migrated_vms: list[UUID] = Field(default_factory=list)
    migration_task_ids: list[UUID] = Field(default_factory=list)
    planned_moves: list[HostEvacuationMoveView] = Field(default_factory=list)


class HostPatchApplyBody(BaseModel):
    """
    Request to verify, stage or complete host package patching in maintenance mode.
    """

    model_config = ConfigDict(extra="forbid")

    stage: Literal["verify", "stage", "complete"] = "verify"
    notes: str = Field(default="", max_length=256)
    reboot_if_needed: bool = False


class HostPatchCheckView(BaseModel):
    """
    Hypervisor/kernel patch inspection report returned by an agent.
    """

    node_id: UUID
    kernel_release: str
    driver: str
    libvirt_version: int
    hypervisor_version: int
    reboot_required: bool
    run_id: UUID

    @classmethod
    def of(cls, node_id: UUID, run: HostPatchRun, info: HostPatchInfo) -> HostPatchCheckView:
        """
        Build the API view of a patch inspection.

        :param node_id: inspected node.
        :param run: recorded audit row.
        :param info: live report from the agent.
        :return: The API view of a patch inspection.
        """
        return cls(
            node_id=node_id,
            kernel_release=info.kernel_release,
            driver=info.driver,
            libvirt_version=info.libvirt_version,
            hypervisor_version=info.hypervisor_version,
            reboot_required=info.reboot_required,
            run_id=run.id,
        )


class HostPatchRunView(BaseModel):
    """
    Recorded host patch check or apply run.
    """

    id: UUID
    node_id: UUID
    actor: str
    action: str
    state: str
    security_only: bool
    reboot_required: bool
    packages: list[dict[str, object]]
    error: str | None
    created_at_unix_ms: int

    @classmethod
    def of(cls, run: HostPatchRun) -> HostPatchRunView:
        """
        Build the API view from a stored ``HostPatchRun`` row.

        :param run: stored patch run record.
        :return: The API view from a stored ``HostPatchRun`` row.
        """
        return cls(
            id=run.id,
            node_id=run.node_id,
            actor=run.actor,
            action=run.action,
            state=run.state,
            security_only=run.security_only,
            reboot_required=run.reboot_required,
            packages=list(run.packages or []),
            error=run.error,
            created_at_unix_ms=unix_ms(run.created_at),
        )
