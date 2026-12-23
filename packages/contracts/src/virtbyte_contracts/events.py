"""
Typed real-time hypervisor event models shared across the agent and backend.
"""

from typing import Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_contracts.observation import Unsigned

__all__ = ["HypervisorEvent", "HypervisorEventFeed"]

DEFAULT_EVENT_CURSOR: Final = 0
DEFAULT_EVENT_LIMIT: Final = 200


class HypervisorEvent(BaseModel):
    """
    A single normalized hypervisor event captured from libvirt.
    """

    model_config = ConfigDict(frozen=True)

    seq: Unsigned = 0
    occurred_at_unix_ms: Unsigned
    source: str = Field(min_length=1, max_length=32)
    kind: str = Field(min_length=1, max_length=64)
    lifecycle: str | None = Field(default=None, max_length=32)
    detail: int | None = None
    domain_uuid: UUID | None = None
    domain_name: str | None = Field(default=None, max_length=256)


class HypervisorEventFeed(BaseModel):
    """
    Incremental catch-up slice of recent hypervisor events for one host agent.
    """

    model_config = ConfigDict(frozen=True)

    events: list[HypervisorEvent]
    next_seq: Unsigned
    dropped: Unsigned = 0
