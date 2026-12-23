"""
Request and response models of the compute API.
"""

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.domain.compute import TaskStatus
from virtbyte_backend.models import ComputeEvent, OperationTask
from virtbyte_backend.models.projections import VmView
from virtbyte_backend.schemas.common import unix_ms
from virtbyte_backend.schemas.pagination import BackwardPage, ForwardPage, Identified
from virtbyte_contracts.commands import CommandKind
from virtbyte_contracts.observation import VmRuntimeState

__all__ = [
    "ActionRequest",
    "AdoptRequest",
    "ComputeEventPage",
    "ComputeEventView",
    "ManagedVmPage",
    "ManagedVmView",
    "PowerOperation",
    "ReconcileRequest",
    "RetryRequest",
    "TaskAccepted",
    "TaskPage",
    "TaskView",
    "UsageView",
]


class PowerOperation(StrEnum):
    """
    The power changes a user may request.
    """

    START = "start"
    SHUTDOWN = "shutdown"
    REBOOT = "reboot"


class UsageView(BaseModel):
    """
    What a project reserves against its limits.
    """

    used_vms: int
    used_vcpus: int
    used_memory_bytes: int
    max_vms: int
    max_vcpus: int
    max_memory_bytes: int


class ManagedVmView(Identified):
    """
    A managed VM and the latest periodic observation of its guest.
    """

    project_id: UUID
    node_id: UUID
    node_name: str
    libvirt_uuid: UUID
    name: str
    vcpus: int
    memory_bytes: int
    generation: int
    desired_power: str
    adopted: bool
    display_name: str
    hardware: dict[str, object]
    deleted_at_unix_ms: int | None
    # ``adopted`` for an existing guest, ``provisioned`` for one the platform created.
    origin: str
    image_version_id: UUID | None
    iso_image_id: UUID | None = None
    storage_policy_id: UUID | None = None
    # From the node's last scan; ``None`` if the node does not report the guest.
    observed_state: VmRuntimeState | None
    stale: bool
    active_task_id: UUID | None
    drift_kind: str | None = None
    drift_detected_at_unix_ms: int | None = None
    owner_user_id: UUID | None = None
    owner_display_name: str | None = None

    @classmethod
    def of(
        cls,
        record: VmView,
        *,
        stale: bool,
        owner_display_name: str | None = None,
    ) -> ManagedVmView:
        """
        Build the API view of a managed VM.

        :param record: VM, node, latest guest observation and unfinished task.
        :param stale: whether the node inventory is outdated.
        :param owner_display_name: optional resolved owner display name.
        :return: The API view of a managed VM.
        """
        vm, node, guest = record.vm, record.node, record.guest
        return cls(
            id=vm.id,
            project_id=vm.project_id,
            node_id=node.id,
            node_name=node.name,
            libvirt_uuid=vm.libvirt_uuid,
            name=vm.name,
            vcpus=vm.vcpus,
            memory_bytes=vm.memory_bytes,
            generation=vm.generation,
            desired_power=vm.desired_power,
            adopted=vm.adopted,
            display_name=vm.display_name or vm.name,
            hardware=vm.hardware,
            deleted_at_unix_ms=unix_ms(vm.deleted_at) if vm.deleted_at else None,
            origin=vm.origin,
            image_version_id=vm.image_version_id,
            iso_image_id=vm.iso_image_id,
            storage_policy_id=vm.storage_policy_id,
            observed_state=VmRuntimeState(guest.state) if guest else None,
            stale=stale,
            active_task_id=record.active_task_id,
            drift_kind=vm.drift_kind,
            drift_detected_at_unix_ms=unix_ms(vm.drift_detected_at) if vm.drift_detected_at else None,
            owner_user_id=vm.owner_user_id,
            owner_display_name=owner_display_name,
        )


class ManagedVmPage(ForwardPage[ManagedVmView]):
    """
    A page of managed VMs.
    """


class TaskView(Identified):
    """
    A durable task and how far it got.
    """

    vm_id: UUID
    node_id: UUID
    kind: CommandKind
    generation: int
    status: TaskStatus
    stage: str
    attempts: int
    last_error: str | None
    # Automatic delivery stopped: an administrator must review and retry.
    requires_operator: bool
    retry_of: UUID | None
    recovery_reason: str | None
    observed_state: VmRuntimeState | None
    created_at_unix_ms: int
    updated_at_unix_ms: int
    deadline_unix_ms: int

    @classmethod
    def of(cls, task: OperationTask) -> TaskView:
        """
        Build the API view of a task.

        :param task: the task.
        :return: The API view of a task.
        """
        return cls(
            id=task.id,
            vm_id=task.vm_id,
            node_id=task.node_id,
            kind=CommandKind(task.kind),
            generation=task.generation,
            status=TaskStatus(task.status),
            stage=task.stage,
            attempts=task.attempts,
            last_error=task.last_error,
            requires_operator=task.requires_operator,
            retry_of=task.retry_of,
            recovery_reason=task.recovery_reason,
            observed_state=VmRuntimeState(task.observed_state) if task.observed_state else None,
            created_at_unix_ms=unix_ms(task.created_at),
            updated_at_unix_ms=unix_ms(task.updated_at),
            deadline_unix_ms=unix_ms(task.deadline),
        )


class TaskPage(BackwardPage[TaskView]):
    """
    A page of tasks, newest first.
    """


class TaskAccepted(BaseModel):
    """
    The answer to a request that queued work: nothing has happened yet.
    """

    task_id: UUID
    vm_id: UUID
    task_url: str
    replayed: bool

    @classmethod
    def of(cls, task: OperationTask, *, replayed: bool) -> TaskAccepted:
        """
        Describe a queued task.

        :param task: the task created, or the one an earlier identical request created.
        :param replayed: whether it is the earlier one.
        :return: A queued task.
        """
        return cls(
            task_id=task.id,
            vm_id=task.vm_id,
            task_url=f"/api/v1/projects/{task.project_id}/tasks/{task.id}",
            replayed=replayed,
        )


class ComputeEventView(Identified):
    """
    One audit or outcome record.
    """

    vm_id: UUID | None
    task_id: UUID | None
    actor: str
    action: str
    request_id: str
    details: dict[str, object]
    recorded_at_unix_ms: int

    @classmethod
    def of(cls, event: ComputeEvent) -> ComputeEventView:
        """
        Build the API view of an event.

        :param event: the event.
        :return: The API view of an event.
        """
        return cls(
            id=event.id,
            vm_id=event.vm_id,
            task_id=event.task_id,
            actor=event.actor,
            action=event.action,
            request_id=event.request_id,
            details=event.details,
            recorded_at_unix_ms=unix_ms(event.recorded_at),
        )


class ComputeEventPage(BackwardPage[ComputeEventView]):
    """
    A page of events, newest first.
    """


class AdoptRequest(BaseModel):
    """
    Take responsibility for a guest a node reported.
    """

    model_config = ConfigDict(extra="forbid")

    node_id: UUID
    libvirt_uuid: UUID


class ActionRequest(BaseModel):
    """
    A power intent, guarded by the generation the caller saw.
    """

    model_config = ConfigDict(extra="forbid")

    operation: PowerOperation
    expected_generation: int = Field(ge=1)
    browser_media_session_id: UUID | None = None


class RetryRequest(BaseModel):
    """
    An administrator's decision to repeat a held task's intent.
    """

    model_config = ConfigDict(extra="forbid")

    expected_generation: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=1024)


class ReconcileRequest(BaseModel):
    """
    Explicit repair request guarded by the VM generation the caller saw.
    """

    model_config = ConfigDict(extra="forbid")

    expected_generation: int = Field(ge=1)
