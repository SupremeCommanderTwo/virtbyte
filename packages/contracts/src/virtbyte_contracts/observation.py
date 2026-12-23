"""
What an agent observes about its host and hypervisor.

Each collector reports either data or an error, never both and never neither, so a
failing collector cannot hide behind stale data. The limits are enforced here, once,
for both the agent that builds an observation and the backend that stores it.
"""

from enum import StrEnum
from typing import Annotated, Final, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

__all__ = [
    "FilesystemObservation",
    "HostObservation",
    "HypervisorObservation",
    "InterfaceObservation",
    "NetworkObservation",
    "NodeObservation",
    "ObservedVm",
    "StoragePoolObservation",
    "StoragePoolState",
    "VmRuntimeState",
]

MAX_TEXT: Final[int] = 512
MAX_ERROR: Final[int] = 256
MAX_MOUNT_POINT: Final[int] = 4096
MAX_LOGICAL_CPUS: Final[int] = 65_536
MAX_LISTED_ITEMS: Final[int] = 256
MAX_VMS: Final[int] = 10_000

type Text = Annotated[str, StringConstraints(max_length=MAX_TEXT)]
type Unsigned = Annotated[int, Field(ge=0)]


class _Observation(BaseModel):
    """
    Base of the observation models: immutable and strict about unknown fields.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")


class VmRuntimeState(StrEnum):
    """
    The power state of a discovered domain.
    """

    RUNNING = "running"
    STOPPED = "stopped"
    PAUSED = "paused"
    SHUTTING_DOWN = "shutting_down"
    CRASHED = "crashed"
    UNKNOWN = "unknown"


class StoragePoolState(StrEnum):
    """
    The state libvirt reports for a storage pool.
    """

    INACTIVE = "inactive"
    BUILDING = "building"
    RUNNING = "running"
    DEGRADED = "degraded"
    INACCESSIBLE = "inaccessible"
    UNKNOWN = "unknown"


class StoragePoolObservation(_Observation):
    """
    A libvirt storage pool of the host. Capacity is host data, not a reservation.
    """

    uuid: UUID
    name: Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEXT)]
    # The libvirt pool type, for example ``dir``, ``logical`` or ``rbd``.
    type: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    state: StoragePoolState
    capacity_bytes: Unsigned
    allocation_bytes: Unsigned
    available_bytes: Unsigned
    target_path: Annotated[str, StringConstraints(max_length=MAX_MOUNT_POINT)] | None = None


class NetworkObservation(_Observation):
    """
    A libvirt virtual network of the host.
    """

    uuid: UUID
    name: Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEXT)]
    active: bool
    bridge: Annotated[str, StringConstraints(max_length=64)] | None = None
    forward_mode: Annotated[str, StringConstraints(max_length=32)] | None = None


class FilesystemObservation(_Observation):
    """
    One mounted filesystem.
    """

    mount_point: Annotated[str, StringConstraints(max_length=MAX_MOUNT_POINT)]
    total_bytes: Unsigned
    available_bytes: Unsigned

    @model_validator(mode="after")
    def _available_fits(self) -> Self:
        """
        Require the available space not to exceed the total.

        :raises ValueError: if it does.
        """
        if self.available_bytes > self.total_bytes:
            raise ValueError("available_bytes exceeds total_bytes")
        return self


class InterfaceObservation(_Observation):
    """
    Traffic counters of one network interface.
    """

    name: Text
    received_bytes: Unsigned
    transmitted_bytes: Unsigned


class HostObservation(_Observation):
    """
    Machine inventory and utilization; never a placement reservation.
    """

    hostname: Text
    os: Text
    kernel: Text
    architecture: Text
    cpu_model: Text
    logical_cpus: Annotated[int, Field(ge=1, le=MAX_LOGICAL_CPUS)]
    physical_cores: Unsigned | None = None
    cpu_usage_percent: Annotated[float, Field(ge=0, le=100)] | None = None
    memory_total_bytes: Unsigned
    memory_available_bytes: Unsigned
    uptime_seconds: Unsigned
    kvm_present: bool
    kvm_accessible: bool
    filesystems: Annotated[list[FilesystemObservation], Field(max_length=MAX_LISTED_ITEMS)]
    interfaces: Annotated[list[InterfaceObservation], Field(max_length=MAX_LISTED_ITEMS)]

    @model_validator(mode="after")
    def _available_fits(self) -> Self:
        """
        Require the available memory not to exceed the total.

        :raises ValueError: if it does.
        """
        if self.memory_available_bytes > self.memory_total_bytes:
            raise ValueError("memory_available_bytes exceeds memory_total_bytes")
        return self


class ObservedVm(_Observation):
    """
    A discovered libvirt domain, not an adopted or managed VM definition.
    """

    uuid: UUID
    name: Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEXT)]
    state: VmRuntimeState
    vcpus: Unsigned
    memory_bytes: Unsigned
    cpu_time_ns: Unsigned | None = None
    memory_used_bytes: Unsigned | None = None
    disk_read_bytes: Unsigned | None = None
    disk_write_bytes: Unsigned | None = None
    net_rx_bytes: Unsigned | None = None
    net_tx_bytes: Unsigned | None = None


class HypervisorObservation(_Observation):
    """
    What libvirt reports about the hypervisor and its domains.
    """

    # KVM support reported by libvirt itself, independent of the agent's device mounts.
    kvm_supported: bool | None = None
    driver: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    libvirt_version: Unsigned
    hypervisor_version: Unsigned
    vms: Annotated[list[ObservedVm], Field(max_length=MAX_VMS)]
    # Pools are optional so an older agent, or a failing pool query, never hides VMs.
    storage_pools: Annotated[list[StoragePoolObservation], Field(max_length=MAX_LISTED_ITEMS)] = Field(
        default_factory=list
    )
    storage_error: Annotated[str, StringConstraints(min_length=1, max_length=MAX_ERROR)] | None = None
    networks: Annotated[list[NetworkObservation], Field(max_length=MAX_LISTED_ITEMS)] = Field(default_factory=list)
    network_error: Annotated[str, StringConstraints(min_length=1, max_length=MAX_ERROR)] | None = None


class NodeObservation(_Observation):
    """
    A full read-only sample: each collector gives data or a failure.
    """

    collected_at_unix_ms: Annotated[int, Field(gt=0)]
    # What the agent is allowed to do beyond observing, for example ``vm-actions-v1``.
    capabilities: Annotated[
        list[Annotated[str, StringConstraints(min_length=1, max_length=64)]], Field(max_length=MAX_LISTED_ITEMS)
    ] = Field(default_factory=list)
    host: HostObservation | None = None
    host_error: Annotated[str, StringConstraints(min_length=1, max_length=MAX_ERROR)] | None = None
    hypervisor: HypervisorObservation | None = None
    hypervisor_error: Annotated[str, StringConstraints(min_length=1, max_length=MAX_ERROR)] | None = None

    @model_validator(mode="after")
    def _each_collector_reports_once(self) -> Self:
        """
        Require data or an error from each collector, never both or neither.

        :raises ValueError: if a collector reported both or neither.
        """
        if (self.host is None) == (self.host_error is None):
            raise ValueError("host must provide data or an error")
        if (self.hypervisor is None) == (self.hypervisor_error is None):
            raise ValueError("hypervisor must provide data or an error")
        return self
