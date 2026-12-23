"""
Task delivery models, artifact resolution, claiming, holding, and response validation helpers.
"""

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final, Protocol, runtime_checkable
from uuid import UUID

from virtbyte_backend.domain.compute import LEASE, MAX_ATTEMPTS, WAIT_STAGES, TaskStatus, expected_state
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.domain.task_request import TaskAuditEvent
from virtbyte_backend.integrations.agent.base import AgentAddress
from virtbyte_backend.models import Node, OperationTask
from virtbyte_backend.repositories.tasks import TaskRepository
from virtbyte_contracts.agent import CAPABILITY_ASYNC_COMMANDS
from virtbyte_contracts.commands import CommandExecution, CommandKind, CommandOutcome, CommandRequest, CommandResponse

__all__ = [
    "MAX_ERROR_LENGTH",
    "AsyncCommandSender",
    "CommandSender",
    "Delivery",
    "DeliveryLease",
    "ExistingPool",
    "ImageTransfer",
    "LocalFile",
    "PoolStreamRelay",
    "RemoteVolume",
    "RemoteVolumeSource",
    "Unavailable",
    "claim_delivery",
    "exhaustion_reason",
    "hold_task",
    "invalid_answer",
    "is_exhausted",
    "record_task_event",
]

MAX_ERROR_LENGTH: Final[int] = 256


class CommandSender(Protocol):
    """
    Whatever can deliver a command, and an image, to an agent.
    """

    async def ensure_image(self, address: AgentAddress, *, sha256: str, source: Path, size: int) -> None:
        """
        Make sure the agent at ``endpoint`` caches an image.

        :param address: agent origin and certificate pin.
        :param sha256: the artifact's digest.
        :param source: the artifact on the backend's disk.
        :param size: its length.
        :raises AgentError: if the agent cannot be trusted, reached or satisfied.
        """
        ...

    async def command(self, endpoint: str, *, pin: bytes, request: CommandRequest) -> CommandResponse:
        """
        Send ``request`` to the agent at ``endpoint``.

        :param endpoint: the agent's origin.
        :param pin: the SHA-256 of the certificate the agent must present.
        :param request: the command; the same one is resent on every retry.
        :raises AgentError: if the agent cannot be trusted, reached or understood.
        :return: The command outcome and any failure reason.
        """
        ...


@runtime_checkable
class AsyncCommandSender(Protocol):
    """
    Transport of asynchronous command executions on capable agents.
    """

    async def submit_command(self, address: AgentAddress, request: CommandRequest) -> CommandExecution:
        """
        Accept a new command or recover its existing execution.

        :param address: Pinned agent origin.
        :param request: Immutable command intent.
        :return: Execution progress.
        """
        ...

    async def command_status(self, address: AgentAddress, command_id: UUID) -> CommandExecution:
        """
        Read the accepted command's current execution.

        :param address: Pinned agent origin.
        :param command_id: Previously accepted command identity.
        :return: Execution progress.
        """
        ...


@runtime_checkable
class PoolStreamRelay(Protocol):
    """
    Optional cross-host agent stream relay for libvirt pool-backed ISOs and images.
    """

    async def ensure_image_stream(
        self,
        address: AgentAddress,
        *,
        sha256: str,
        size: int,
        chunks_factory: Callable[[], AsyncIterator[bytes]],
    ) -> None:
        """
        Ensure the target agent caches an image/ISO from ``chunks_factory()``.

        :param address: agent origin and certificate pin.
        :param sha256: artifact digest.
        :param size: exact artifact byte length.
        :param chunks_factory: callable returning the byte stream if absent on destination.
        """
        ...

    async def open_pool_volume_stream(
        self, endpoint: str, *, pin: bytes, pool_uuid: UUID, volume_name: str
    ) -> AsyncIterator[bytes]:
        """
        Open a streaming download of a libvirt pool volume from a source agent.

        :param endpoint: source agent origin URL.
        :param pin: source agent certificate SHA-256 bytes.
        :param pool_uuid: source libvirt pool UUID.
        :param volume_name: volume filename.
        """
        ...


@dataclass(frozen=True, slots=True)
class RemoteVolumeSource:
    """
    Source libvirt pool volume on another agent host used for cross-host relay.
    """

    endpoint: str
    pin: bytes
    pool_uuid: UUID
    volume_name: str


@dataclass(frozen=True, slots=True)
class LocalFile:
    """
    Backend file to send to the agent.
    """

    sha256: str
    size: int
    source: Path


@dataclass(frozen=True, slots=True)
class RemoteVolume:
    """
    Pool volume to relay over pinned connections.
    """

    sha256: str
    size: int
    remote: RemoteVolumeSource


@dataclass(frozen=True, slots=True)
class ExistingPool:
    """
    Pool already visible to the destination.
    """

    resolved_pool_uuid: UUID


@dataclass(frozen=True, slots=True)
class Unavailable:
    """
    Required artifact that cannot currently be delivered.
    """

    reason: str


type ImageTransfer = LocalFile | RemoteVolume | ExistingPool | Unavailable


@dataclass(frozen=True, slots=True)
class Delivery:
    """
    A claimed task, with what is needed to send it and to record the result.
    """

    task_id: UUID
    claim_epoch: int
    request: CommandRequest
    endpoint: str
    pin: bytes
    cluster_id: UUID
    async_commands: bool = False
    image: ImageTransfer | None = None
    iso: ImageTransfer | None = None


@dataclass(frozen=True, slots=True)
class DeliveryLease:
    """
    Worker identity and lease start timestamp.
    """

    worker: str
    now: datetime


def claim_delivery(tasks: TaskRepository, task: OperationTask, node: Node, lease: DeliveryLease) -> Delivery:
    """
    Mark a task as running under a fresh lease and describe its delivery.

    :param tasks: the task repository of the open transaction.
    :param task: the task, locked.
    :param node: the node that will receive it.
    :param lease: worker identity and lease timestamp.
    """
    task.status = TaskStatus.RUNNING.value
    task.stage = "delivering"
    task.attempts += 1
    task.claim_epoch += 1

    task.worker_id = lease.worker
    task.lease_until = lease.now + LEASE
    task.updated_at = lease.now

    tasks.step(task, f"delivering (attempt {task.attempts})")
    return Delivery(
        task_id=task.id,
        claim_epoch=task.claim_epoch,
        request=CommandRequest.model_validate(task.command),
        endpoint=node.endpoint,
        pin=node.certificate_sha256,
        cluster_id=node.cluster_id,
        async_commands=CAPABILITY_ASYNC_COMMANDS in node.capabilities,
    )


def is_exhausted(task: OperationTask, now: datetime) -> bool:
    """
    Tell whether a task has used its deliveries or passed its deadline.

    :param task: the task.
    :param now: the current time.
    """
    return now > task.deadline or (task.attempts >= MAX_ATTEMPTS and task.stage not in WAIT_STAGES)


def exhaustion_reason(task: OperationTask) -> str:
    """
    Describe which limit a task ran into.

    :param task: the task.
    :return: Which limit a task ran into.
    """
    if task.attempts >= MAX_ATTEMPTS and task.stage not in WAIT_STAGES:
        return "retry budget exhausted"

    return "deadline passed before delivery"


def hold_task(tasks: TaskRepository, task: OperationTask, now: datetime, reason: str) -> None:
    """
    Stop automatic delivery and keep the task's claim on its VM.

    :param tasks: the task repository of the open transaction.
    :param task: the task.
    :param now: the current time.
    :param reason: why it is held.
    """
    task.status = TaskStatus.WAITING.value
    task.stage = "operator_recovery_required"
    task.requires_operator = True

    task.last_error = reason[:MAX_ERROR_LENGTH]
    task.lease_until = None
    task.updated_at = now

    tasks.step(task, "operator_recovery_required")
    record_task_event(
        tasks, task, "engine", TaskAuditEvent("task.held", {"reason": task.last_error, "node": task.node_id}, now)
    )


def invalid_answer(task: OperationTask, response: CommandResponse | None) -> str | None:
    """
    Return why an answer cannot be believed, or ``None`` if it can.

    :param task: the task answered.
    :param response: the agent's answer.
    :return: Why an answer cannot be believed, or ``None`` if it can.
    """
    if response is None:
        return None

    if response.command_id != task.command_id:
        return "the agent answered a different command"

    if response.outcome is not CommandOutcome.SUCCEEDED:
        return None

    kind = CommandKind(task.kind)
    if kind in (CommandKind.DELETE, CommandKind.CLEANUP, CommandKind.BACKUP_DELETE):
        return None

    snap = task.command.get("snapshot") if isinstance(task.command, dict) else None
    live_snapshot = bool(snap.get("live")) if isinstance(snap, dict) else False
    move = task.command.get("disk_move") if isinstance(task.command, dict) else None
    live_disk_move = bool(move.get("live")) if isinstance(move, dict) else False

    configure = task.command.get("configure")
    iso_only = bool(configure.get("iso_only")) if isinstance(configure, dict) else False
    wanted = expected_state(kind, live_snapshot=live_snapshot, live_disk_move=live_disk_move, iso_only=iso_only)
    invalid_state = response.observed_state is None or (wanted is not None and response.observed_state is not wanted)
    if invalid_state:
        return "the agent reported success without the expected power state"

    return None


def record_task_event(tasks: TaskRepository, task: OperationTask, actor: str, event: TaskAuditEvent) -> None:
    """
    Add a compute event for an outcome decided by the platform or an agent.

    :param tasks: the task repository of the open transaction.
    :param task: the task concerned.
    :param actor: who decided it: an agent or the engine.
    :param event: audit action, details and timestamp.
    """
    tasks.event(task, AuditContext(actor, f"task:{task.id}"), event)
