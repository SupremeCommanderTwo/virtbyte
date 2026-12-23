"""
Host and per-VM live telemetry extraction and ingestion helpers.
"""

from collections.abc import Awaitable, Callable
from uuid import UUID

from virtbyte_backend.domain.operations_ha import compute_vm_cpu_percent
from virtbyte_backend.models import ManagedVm, Node
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.operations_ha import AlarmEventView, MetricSampleCreate, MetricSampleView

__all__ = ["ingest_node_and_vm_telemetry"]

IngestFn = Callable[[MetricSampleCreate], Awaitable[tuple[MetricSampleView, list[AlarmEventView]]]]


async def ingest_node_and_vm_telemetry(
    node: Node,
    *,
    vms: ManagedVmRepository,
    ingest: IngestFn,
    prev_vm_cpu: dict[UUID, tuple[int, int]] | None = None,
) -> tuple[MetricSampleView, list[AlarmEventView]] | None:
    """
    Record per-VM telemetry from ``node.hypervisor`` and host telemetry from ``node.host``.

    :param node: freshly polled host node ORM row.
    :param vms: managed VM repository for resolving ``libvirt_uuid`` to platform VM IDs.
    :param ingest: callback persisting a ``MetricSampleCreate`` and evaluating alarms.
    :param prev_vm_cpu: optional mutable cache mapping ``libvirt_uuid`` to ``(ms, cpu_time_ns)``.
    """
    await _record_vm_telemetry(node, vms=vms, ingest=ingest, prev_vm_cpu=prev_vm_cpu)
    host = node.host or {}
    if not host:
        return None

    mem_total = int(host.get("memory_total_bytes") or 0)
    mem_avail = int(host.get("memory_available_bytes") or 0)
    mem_used = max(0, mem_total - mem_avail)
    cpu_pct = float(host.get("cpu_usage_percent") or 0.0)
    return await ingest(
        MetricSampleCreate(
            target_kind="node",
            target_id=node.id,
            cpu_percent=cpu_pct,
            memory_used_bytes=mem_used,
            memory_total_bytes=mem_total,
        )
    )


async def _record_vm_telemetry(
    node: Node,
    *,
    vms: ManagedVmRepository,
    ingest: IngestFn,
    prev_vm_cpu: dict[UUID, tuple[int, int]] | None,
) -> None:
    """
    Persist per-VM metric samples for live managed guests reported in ``node.hypervisor``.

    :param node: freshly polled host node.
    :param vms: managed VM repository.
    :param ingest: metric ingestion callback.
    :param prev_vm_cpu: optional cache tracking prior ``(ms, cpu_time_ns)`` by ``libvirt_uuid``.
    """
    hypervisor = node.hypervisor or {}
    observed_vms = hypervisor.get("vms") or []
    if not isinstance(observed_vms, list) or not observed_vms:
        return

    live_by_uuid = {vm.libvirt_uuid: vm for vm in await vms.live_on_node(node.id)}
    if not live_by_uuid:
        return

    sampled_ms = int(node.collected_at_unix_ms or 0)
    for entry in observed_vms:
        if not isinstance(entry, dict):
            continue

        sample = _sample_for_entry(entry, live_by_uuid=live_by_uuid, sampled_ms=sampled_ms, prev_vm_cpu=prev_vm_cpu)
        if sample is not None:
            await ingest(sample)


def _sample_for_entry(
    entry: dict[str, object],
    *,
    live_by_uuid: dict[UUID, ManagedVm],
    sampled_ms: int,
    prev_vm_cpu: dict[UUID, tuple[int, int]] | None,
) -> MetricSampleCreate | None:
    """
    Convert one serialized ``ObservedVm`` dictionary into a ``MetricSampleCreate`` payload.

    :param entry: serialized ``ObservedVm`` mapping.
    :param live_by_uuid: live managed VMs keyed by ``libvirt_uuid``.
    :param sampled_ms: observation collection timestamp in Unix milliseconds.
    :param prev_vm_cpu: optional previous cumulative CPU counter cache.
    """
    raw_uuid = entry.get("uuid")
    if raw_uuid is None:
        return None

    try:
        managed = live_by_uuid.get(UUID(str(raw_uuid)))
    except ValueError:
        return None

    if managed is None or entry.get("state") != "running":
        return None

    return _build_vm_sample(managed, entry, sampled_ms=sampled_ms, prev_vm_cpu=prev_vm_cpu)


def _build_vm_sample(
    vm: ManagedVm,
    entry: dict[str, object],
    *,
    sampled_ms: int,
    prev_vm_cpu: dict[UUID, tuple[int, int]] | None,
) -> MetricSampleCreate | None:
    """
    Assemble a ``MetricSampleCreate`` payload from runtime counters on ``entry``.

    :param vm: matching managed VM row.
    :param entry: serialized ``ObservedVm`` mapping.
    :param sampled_ms: observation collection timestamp in Unix milliseconds.
    :param prev_vm_cpu: optional previous cumulative CPU counter cache.
    """
    cpu_ns = _opt_int(entry.get("cpu_time_ns"))
    mem_used = _opt_int(entry.get("memory_used_bytes"))
    disk_rd = _opt_int(entry.get("disk_read_bytes"))
    disk_wr = _opt_int(entry.get("disk_write_bytes"))

    net_rx = _opt_int(entry.get("net_rx_bytes"))
    net_tx = _opt_int(entry.get("net_tx_bytes"))
    has_counters = any(val is not None for val in (cpu_ns, mem_used, disk_rd, disk_wr, net_rx, net_tx))
    if not has_counters:
        return None

    prev = prev_vm_cpu.get(vm.libvirt_uuid) if prev_vm_cpu is not None else None
    cpu_pct = compute_vm_cpu_percent(prev, cpu_time_ns=cpu_ns, sampled_at_unix_ms=sampled_ms, vcpus=vm.vcpus)
    if prev_vm_cpu is not None:
        _remember_cpu(prev_vm_cpu, vm.libvirt_uuid, sampled_ms=sampled_ms, cpu_ns=cpu_ns)

    mem_total = _opt_int(entry.get("memory_bytes")) or vm.memory_bytes
    return MetricSampleCreate(
        target_kind="vm",
        target_id=vm.id,
        cpu_percent=cpu_pct,
        memory_used_bytes=mem_used if mem_used is not None else 0,
        memory_total_bytes=mem_total,
        disk_read_bytes=disk_rd if disk_rd is not None else 0,
        disk_write_bytes=disk_wr if disk_wr is not None else 0,
        net_rx_bytes=net_rx if net_rx is not None else 0,
        net_tx_bytes=net_tx if net_tx is not None else 0,
    )


def _remember_cpu(
    cache: dict[UUID, tuple[int, int]],
    libvirt_uuid: UUID,
    *,
    sampled_ms: int,
    cpu_ns: int | None,
) -> None:
    """
    Cache the latest cumulative CPU time sample when both timestamp and counter are valid.

    :param cache: mutable cache mapping ``libvirt_uuid`` to ``(ms, cpu_time_ns)``.
    :param libvirt_uuid: domain UUID.
    :param sampled_ms: observation collection timestamp in Unix milliseconds.
    :param cpu_ns: cumulative CPU nanoseconds, if reported.
    """
    if cpu_ns is not None and sampled_ms > 0:
        cache[libvirt_uuid] = (sampled_ms, cpu_ns)


def _opt_int(value: object) -> int | None:
    """
    Parse an optional non-negative integer value from JSONB observation payloads.

    :param value: JSON scalar value.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None

    return value if value >= 0 else None
