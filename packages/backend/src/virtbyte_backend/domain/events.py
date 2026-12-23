"""
The kinds of infrastructure event the collector records.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import UUID

__all__ = ["EventKind", "InfrastructureNotice"]


class EventKind(StrEnum):
    """
    What an infrastructure event reports.
    """

    VM_DISCOVERED = "vm.discovered"
    VM_REMOVED = "vm.removed"
    VM_STATE_CHANGED = "vm.state_changed"
    VM_DRIFT_DETECTED = "vm.drift_detected"
    VM_DRIFT_RESOLVED = "vm.drift_resolved"
    VM_REPAIR_QUEUED = "vm.repair_queued"
    NODE_CONNECTION_LOST = "node.connection_lost"
    NODE_CONNECTION_RESTORED = "node.connection_restored"


@dataclass(frozen=True, slots=True)
class InfrastructureNotice:
    """
    Event kind, observation time, optional domain identity and extra facts.
    """

    kind: EventKind
    now: datetime
    domain_uuid: UUID | None = None
    name: str | None = None
    details: dict[str, object] = field(default_factory=dict)
