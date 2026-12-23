"""
An internal intent for constructing one durable guest task.
"""

from dataclasses import dataclass
from uuid import UUID

from virtbyte_contracts.commands import (
    BackupSpec,
    CleanupSpec,
    CommandKind,
    ConfigureSpec,
    DeleteSpec,
    DiskMoveSpec,
    DiskResizeSpec,
    FtConfigureSpec,
    HotPlugCpuMemSpec,
    HotPlugDeviceSpec,
    LiveMigrateSpec,
    OvaExportSpec,
    ProvisionSpec,
    SnapshotSpec,
    VmCloneSpec,
)

__all__ = ["PowerAction", "TaskIntent"]

type TaskPayload = (
    BackupSpec
    | CleanupSpec
    | ConfigureSpec
    | DeleteSpec
    | DiskMoveSpec
    | DiskResizeSpec
    | FtConfigureSpec
    | HotPlugCpuMemSpec
    | HotPlugDeviceSpec
    | LiveMigrateSpec
    | OvaExportSpec
    | ProvisionSpec
    | SnapshotSpec
    | VmCloneSpec
)


@dataclass(frozen=True, slots=True)
class TaskIntent:
    """
    The command kind, its single payload, and the optional delivery delay.
    """

    kind: CommandKind
    payload: TaskPayload | None = None
    delay_seconds: int = 0
    retry_of: UUID | None = None
    browser_media_session_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class PowerAction:
    """
    Requested power operation, expected VM generation and delivery delay.
    """

    kind: CommandKind
    expected_generation: int
    delay_seconds: int = 0
    browser_media_session_id: UUID | None = None
