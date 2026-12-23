"""
Schemas for live streamed hypervisor and control-plane UI notification events.
"""

from uuid import UUID

from pydantic import BaseModel

__all__ = ["LiveEventNotice"]


class LiveEventNotice(BaseModel):
    """
    Compact live notification pushed over Server-Sent Events to authorized browsers.
    """

    seq: int
    occurred_at_unix_ms: int
    source: str
    kind: str
    lifecycle: str | None = None
    detail: int | None = None
    node_id: UUID
    cluster_id: UUID
    project_id: UUID | None = None
    vm_id: UUID | None = None
    task_id: UUID | None = None
    domain_uuid: UUID | None = None
    domain_name: str | None = None
