"""
Request and response models of the snapshots API.
"""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.models import OperationTask, VmSnapshot
from virtbyte_backend.schemas.common import unix_ms
from virtbyte_backend.schemas.compute import TaskAccepted

__all__ = [
    "SnapshotAccepted",
    "SnapshotCreate",
    "SnapshotDelete",
    "SnapshotDeleteAllResult",
    "SnapshotRevert",
    "SnapshotView",
    "_Guarded",
]


class SnapshotView(BaseModel):
    """
    A snapshot and what reverting to it would restore.
    """

    id: UUID
    name: str
    description: str | None
    state: str
    error: str | None
    vcpus: int
    memory_mib: int
    live: bool
    include_memory: bool
    parent_id: UUID | None = None
    is_current: bool = False
    created_at_unix_ms: int

    @classmethod
    def of(cls, snapshot: VmSnapshot) -> SnapshotView:
        """
        Build the API view of a snapshot.

        :param snapshot: the snapshot.
        :return: The API view of a snapshot.
        """
        return cls(
            id=snapshot.id,
            name=snapshot.name,
            description=snapshot.description,
            state=snapshot.state,
            error=snapshot.error,
            vcpus=int(snapshot.config["vcpus"]),
            memory_mib=int(snapshot.config["memory_mib"]),
            live=snapshot.live,
            include_memory=snapshot.include_memory,
            parent_id=snapshot.parent_id,
            is_current=snapshot.is_current,
            created_at_unix_ms=unix_ms(snapshot.created_at),
        )


class SnapshotAccepted(TaskAccepted):
    """
    A queued snapshot command: nothing has happened on the host yet.
    """

    snapshot_id: UUID

    @classmethod
    def for_snapshot(cls, task: OperationTask, snapshot_id: UUID, *, replayed: bool) -> SnapshotAccepted:
        """
        Describe a queued snapshot command.

        :param task: the task created, or the one an earlier identical request created.
        :param snapshot_id: the snapshot it concerns.
        :param replayed: whether it is the earlier one.
        :return: A queued snapshot command.
        """
        return cls(
            task_id=task.id,
            vm_id=task.vm_id,
            task_url=f"/api/v1/projects/{task.project_id}/tasks/{task.id}",
            replayed=replayed,
            snapshot_id=snapshot_id,
        )


class _Guarded(BaseModel):
    """
    Base of the requests: strict, and guarded by the generation the caller saw.
    """

    model_config = ConfigDict(extra="forbid")

    expected_generation: int = Field(ge=1)


class SnapshotCreate(_Guarded):
    """
    A new snapshot of a stopped or (when ``live=True``) running VM.
    """

    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    live: bool = False
    include_memory: bool = False
    quiesce: bool = False


class SnapshotRevert(_Guarded):
    """
    Return the VM to a snapshot; its exact name is typed to confirm.
    """

    confirmation_name: str = Field(min_length=1, max_length=128)


class SnapshotDelete(_Guarded):
    """
    Delete a snapshot.
    """


class SnapshotDeleteAllResult(BaseModel):
    """
    Outcome of deleting failed snapshots and queueing the next leaf snapshot removal.
    """

    removed_failed_count: int
    remaining_count: int
    queued: SnapshotAccepted | None = None
