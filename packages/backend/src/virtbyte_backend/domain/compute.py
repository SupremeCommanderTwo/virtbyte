"""
Decisions about tasks and quotas that need no database, HTTP or libvirt.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Final

from pydantic import BaseModel

from virtbyte_contracts.commands import LONG_COMMAND_KINDS, SNAPSHOT_KINDS, CommandKind, HardwareProfile
from virtbyte_contracts.observation import VmRuntimeState

__all__ = [
    "ACTIVE_STATUSES",
    "COMMAND_DEADLINE",
    "LEASE",
    "MAX_ATTEMPTS",
    "WAIT_STAGES",
    "Quota",
    "TaskStatus",
    "Usage",
    "UserQuotaLimits",
    "UserResourceUsage",
    "backoff",
    "command_deadline",
    "expected_state",
    "fingerprint",
    "hardware_sizing_refusal",
    "over_quota",
    "over_user_quota",
]

COMMAND_DEADLINE = timedelta(minutes=5)
LONG_COMMAND_DEADLINE = timedelta(minutes=30)
WAIT_STAGES: Final = frozenset({"waiting-for-guest", "agent-busy", "browser-media", "starting", "stopping"})
LEASE = timedelta(seconds=45)
MAX_ATTEMPTS: Final[int] = 8
MAX_BACKOFF_SECONDS: Final[float] = 60.0


class TaskStatus(StrEnum):
    """
    Where a task is in its life.
    """

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    WAITING = "WAITING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    SUPERSEDED = "SUPERSEDED"


# A VM may have at most one task in these states.
ACTIVE_STATUSES = (TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.WAITING)


@dataclass(frozen=True, slots=True)
class Usage:
    """
    What a project's managed VMs reserve, whether running or not.
    """

    vms: int
    vcpus: int
    memory_bytes: int


@dataclass(frozen=True, slots=True)
class Quota:
    """
    A project's limits.
    """

    max_vms: int
    max_vcpus: int
    max_memory_bytes: int


def over_quota(quota: Quota, used: Usage, vcpus: int, memory_bytes: int) -> str | None:
    """
    Name the first limit that adding one VM would exceed.

    :param quota: the project's limits.
    :param used: what its VMs already reserve.
    :param vcpus: the new VM's vCPUs.
    :param memory_bytes: the new VM's memory.
    :return: ``vms``, ``vcpus`` or ``memory``, or ``None`` if it fits.
    """
    if used.vms + 1 > quota.max_vms:
        return "vms"

    if used.vcpus + vcpus > quota.max_vcpus:
        return "vcpus"

    if used.memory_bytes + memory_bytes > quota.max_memory_bytes:
        return "memory"

    return None


@dataclass(frozen=True, slots=True)
class UserQuotaLimits:
    """
    Configured per-user quota ceilings; ``None`` means no limit on that metric.
    """

    max_vms: int | None = None
    max_vcpus: int | None = None
    max_memory_bytes: int | None = None
    max_disk_bytes: int | None = None
    max_snapshot_bytes: int | None = None
    max_backup_bytes: int | None = None


@dataclass(frozen=True, slots=True)
class UserResourceUsage:
    """
    Current live resource footprint owned by one user.
    """

    vms: int = 0
    vcpus: int = 0
    memory_bytes: int = 0
    disk_bytes: int = 0
    snapshot_bytes: int = 0
    backup_bytes: int = 0


def over_user_quota(limits: UserQuotaLimits, used: UserResourceUsage, delta: UserResourceUsage) -> str | None:
    """
    Name the first quota metric exceeded by the requested change.

    :param limits: configured user quota bounds.
    :param used: current user resource footprint.
    :param delta: positive or negative changes to the user's resource footprint.
    """
    checks = (
        ("vms", delta.vms, limits.max_vms, used.vms + delta.vms),
        ("vcpus", delta.vcpus, limits.max_vcpus, used.vcpus + delta.vcpus),
        ("memory", delta.memory_bytes, limits.max_memory_bytes, used.memory_bytes + delta.memory_bytes),
        ("disk_space", delta.disk_bytes, limits.max_disk_bytes, used.disk_bytes + delta.disk_bytes),
        ("snapshot_space", delta.snapshot_bytes, limits.max_snapshot_bytes, used.snapshot_bytes + delta.snapshot_bytes),
        ("backup_space", delta.backup_bytes, limits.max_backup_bytes, used.backup_bytes + delta.backup_bytes),
    )
    for label, change, ceiling, projected in checks:
        exceeded = change > 0 and ceiling is not None and projected > ceiling
        if exceeded:
            return label

    return None


def command_deadline(kind: CommandKind) -> timedelta:
    """
    Allocate a longer delivery window for storage-intensive operations.

    :param kind: Command intent.
    :return: Maximum time from planned dispatch to completion.
    """
    if kind in LONG_COMMAND_KINDS:
        return LONG_COMMAND_DEADLINE

    return COMMAND_DEADLINE


def backoff(attempts: int, jitter: float) -> timedelta:
    """
    Return how long to wait before the next delivery.

    :param attempts: how many deliveries were made so far.
    :param jitter: a factor between 0.5 and 1.5 that spreads retries apart.
    :return: How long to wait before the next delivery.
    """
    seconds = min(MAX_BACKOFF_SECONDS, float(2 ** min(attempts, 10)))
    return timedelta(seconds=seconds * jitter)


def expected_state(
    kind: CommandKind, *, live_snapshot: bool = False, live_disk_move: bool = False, iso_only: bool = False
) -> VmRuntimeState | None:
    """
    Return the power state a successful command must report.

    :param kind: the command.
    :param live_snapshot: whether a snapshot command ran live on a running guest.
    :param live_disk_move: whether a disk move ran as live Storage vMotion.
    :param iso_only: whether configuration changes only CD-ROM media.
    :return: ``None`` for operations valid in either running or stopped state.
    """
    if kind in (CommandKind.START, CommandKind.REBOOT, CommandKind.FORCE_REBOOT):
        return VmRuntimeState.RUNNING

    if kind is CommandKind.SNAPSHOT_CREATE and live_snapshot:
        return VmRuntimeState.RUNNING

    if kind is CommandKind.DISK_MOVE and live_disk_move:
        return None

    if kind is CommandKind.CONFIGURE and iso_only:
        return None

    stopped_kinds = (
        CommandKind.SHUTDOWN,
        CommandKind.PROVISION,
        CommandKind.FORCE_STOP,
        CommandKind.CONFIGURE,
        *SNAPSHOT_KINDS,
        CommandKind.BACKUP_CREATE,
        CommandKind.BACKUP_RESTORE,
        CommandKind.DISK_MOVE,
        CommandKind.OVA_EXPORT,
    )
    if kind in stopped_kinds:
        return VmRuntimeState.STOPPED

    return None


def fingerprint(**fields: object) -> bytes:
    """
    Hash a request's meaningful content for idempotency.

    :param fields: everything that makes two requests the same request.
    """
    text = json.dumps(fields, sort_keys=True, default=_plain, separators=(",", ":"))
    return hashlib.sha256(text.encode()).digest()


def hardware_sizing_refusal(vcpus: int, memory_mib: int, hardware: HardwareProfile) -> str | None:
    """
    Say why a VM's sizing cannot satisfy its hardware profile, or ``None`` if valid.

    :param vcpus: requested virtual CPU count.
    :param memory_mib: requested memory in MiB.
    :param hardware: the VM's hardware profile.
    """
    topology = (hardware.cpu_sockets, hardware.cpu_cores, hardware.cpu_threads)
    if all(part is not None for part in topology):
        total = (hardware.cpu_sockets or 0) * (hardware.cpu_cores or 0) * (hardware.cpu_threads or 0)
        if total != vcpus:
            return (
                f"CPU topology {hardware.cpu_sockets}x{hardware.cpu_cores}x{hardware.cpu_threads}"
                f" must equal {vcpus} vCPUs"
            )

    if hardware.numa_nodes is not None:
        if vcpus < hardware.numa_nodes:
            return f"vCPUs ({vcpus}) must be at least numa_nodes ({hardware.numa_nodes})"

        if memory_mib < hardware.numa_nodes:
            return f"memory_mib ({memory_mib}) must be at least numa_nodes ({hardware.numa_nodes})"

    return None


def _plain(value: object) -> object:
    """
    Turn a value JSON cannot encode into one it can: a model into its fields, anything else into text.

    :param value: the value.
    """
    return value.model_dump(mode="json") if isinstance(value, BaseModel) else str(value)
