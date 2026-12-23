"""
Idempotent task request metadata, audit details, and quota sizing.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from virtbyte_backend.domain.operation_context import OperationContext

__all__ = ["TaskAuditEvent", "TaskRef", "TaskRequest", "VmReservation"]


@dataclass(frozen=True, slots=True)
class TaskRequest:
    """
    Operation identity and fingerprint used for replay and task admission.
    """

    context: OperationContext
    operation: str
    digest: bytes


@dataclass(frozen=True, slots=True)
class TaskAuditEvent:
    """
    Audit action, structured detail fields and optional observation time.
    """

    action: str
    details: Mapping[str, object]
    recorded_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class VmReservation:
    """
    VM CPU and memory reservation and net addition to disk space.
    """

    vcpus: int
    memory_bytes: int
    add_disk_bytes: int = 0


@dataclass(frozen=True, slots=True)
class TaskRef:
    """
    Durable task identity within its owning project.
    """

    project_id: UUID
    task_id: UUID
