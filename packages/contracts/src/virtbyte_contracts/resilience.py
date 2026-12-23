"""
Typed contracts for live migration preparation and HA host fencing (Slices 29-31).
"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

__all__ = [
    "HostFenceRequest",
    "HostFenceResult",
    "MigrationPrepareResult",
    "MigrationPrepareSpec",
]


class _ContractModel(BaseModel):
    """
    Strict frozen wire model for resilience operations.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")


class MigrationPrepareSpec(_ContractModel):
    """
    Request sent to a destination agent before starting a live migration.
    """

    vm_id: UUID
    libvirt_uuid: UUID
    vm_name: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    source_node_id: UUID
    source_endpoint: Annotated[str, StringConstraints(min_length=1, max_length=512)]
    required_pool_uuids: list[UUID] = Field(default_factory=list, max_length=16)
    bandwidth_mbps: Annotated[int, Field(ge=0, le=100_000)] = 0
    max_downtime_ms: Annotated[int, Field(ge=10, le=60_000)] = 300
    encrypted: bool = True


class MigrationPrepareResult(_ContractModel):
    """
    Destination readiness check reported by the receiving host agent.
    """

    ready: bool
    target_uri: Annotated[str, StringConstraints(min_length=1, max_length=512)]
    cpu_compatible: bool
    shared_pools_verified: list[UUID] = Field(default_factory=list)
    message: Annotated[str, StringConstraints(max_length=256)] | None = None


class HostFenceRequest(_ContractModel):
    """
    Request sent to fence an unhealthy or isolated host before HA restarts.
    """

    reason: Annotated[str, StringConstraints(min_length=1, max_length=256)]
    mode: Literal["watchdog", "power_cycle", "shutdown"] = "shutdown"
    dry_run: bool = False


class HostFenceResult(_ContractModel):
    """
    Outcome of a host fencing request.
    """

    fenced: bool
    mode: str
    stopped_vms: list[UUID] = Field(default_factory=list)
    message: Annotated[str, StringConstraints(min_length=1, max_length=256)]
