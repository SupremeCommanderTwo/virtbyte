"""
Pure domain evaluators for Slice 23 (metrics, alarms, capacity planning) and Slice 24 (API tokens).
"""

import hashlib
import secrets
from dataclasses import dataclass
from typing import Final, Protocol
from urllib.parse import urlsplit

__all__ = [
    "CapacityForecast",
    "CapacityTotals",
    "MeanUtilization",
    "MetricValues",
    "alarm_triggered",
    "compute_capacity_forecast",
    "compute_vm_cpu_percent",
    "generate_api_token",
    "hash_api_token",
    "metric_value",
    "valid_webhook_url",
]

GIB: Final[int] = 1 << 30
TOKEN_PREFIX: Final[str] = "vb_"  # noqa: S105 - non-secret Bearer format prefix

DEFAULT_ALARM_EVENT_LIMIT: Final = 100
DEFAULT_METRIC_SAMPLE_LIMIT: Final = 120
DEFAULT_REPLICA_VERSION: Final = "0.1.0"
DEFAULT_SCHEDULED_TASK_LIMIT: Final = 50


@dataclass(frozen=True, slots=True)
class CapacityForecast:
    """
    Cluster-wide compute & memory saturation summary and headroom estimation.
    """

    total_cpus: int
    reserved_vcpus: int
    total_memory_bytes: int
    reserved_memory_bytes: int
    avg_cpu_utilization_pct: float
    avg_memory_utilization_pct: float
    estimated_remaining_small_vms: int
    saturation_status: str


class MetricValues(Protocol):
    """
    Scalar monitoring values accepted by the alarm evaluator.
    """

    cpu_percent: float
    memory_used_bytes: int
    memory_total_bytes: int
    disk_read_bytes: int
    disk_write_bytes: int
    net_rx_bytes: int
    net_tx_bytes: int


@dataclass(frozen=True, slots=True)
class CapacityTotals:
    """
    Total and reserved CPU and memory resources of a cluster.
    """

    total_cpus: int
    reserved_vcpus: int
    total_memory_bytes: int
    reserved_memory_bytes: int


@dataclass(frozen=True, slots=True)
class MeanUtilization:
    """
    Mean observed CPU and memory utilization percentages.
    """

    cpu_pct: float
    memory_pct: float


def metric_value(metric: str, sample: MetricValues) -> float:
    """
    Extract a scalar metric value from a sample for alarm evaluation.

    :param metric: metric identifier (cpu_percent, memory_percent, disk_bytes or net_bytes).
    :param sample: sampled resource and IO values.
    """
    if metric == "cpu_percent":
        return float(sample.cpu_percent)

    if metric == "memory_percent":
        return (sample.memory_used_bytes / sample.memory_total_bytes * 100.0) if sample.memory_total_bytes > 0 else 0.0

    if metric == "disk_bytes":
        return float(sample.disk_read_bytes + sample.disk_write_bytes)

    return float(sample.net_rx_bytes + sample.net_tx_bytes)


def alarm_triggered(operator: str, observed: float, threshold: float) -> bool:
    """
    Evaluate an alarm threshold predicate.

    :param operator: comparison operator (``gt``, ``gte``, ``lt``, ``lte``).
    :param observed: sampled metric value.
    :param threshold: rule threshold.
    """
    if operator == "gt":
        return observed > threshold

    if operator == "gte":
        return observed >= threshold

    if operator == "lt":
        return observed < threshold

    return observed <= threshold


def valid_webhook_url(url: str) -> bool:
    """
    Verify a webhook notification URL uses HTTP(S) with an explicit non-empty hostname.

    :param url: destination URL string.
    """
    parts = urlsplit(url.strip())
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def compute_capacity_forecast(totals: CapacityTotals, utilization: MeanUtilization) -> CapacityForecast:
    """
    Compute headroom in units of small (2 vCPU, 2 GiB) VMs and saturation status.

    :param totals: physical and reserved resources.
    :param utilization: observed mean node utilization.
    :return: Headroom in units of small (2 vCPU, 2 GiB) VMs and saturation status.
    """
    free_cpus = max(0, totals.total_cpus - totals.reserved_vcpus)
    free_mem = max(0, totals.total_memory_bytes - totals.reserved_memory_bytes)
    by_cpu = free_cpus // 2
    by_mem = free_mem // (2 * GIB)
    remaining = min(by_cpu, by_mem)

    cpu_ratio = (totals.reserved_vcpus / totals.total_cpus * 100.0) if totals.total_cpus > 0 else 100.0
    mem_ratio = (
        (totals.reserved_memory_bytes / totals.total_memory_bytes * 100.0) if totals.total_memory_bytes > 0 else 100.0
    )
    peak = max(cpu_ratio, mem_ratio, utilization.cpu_pct, utilization.memory_pct)

    if peak >= 85.0 or remaining == 0:
        status = "CRITICAL"
    elif peak >= 70.0:
        status = "WARNING"
    else:
        status = "HEALTHY"

    return CapacityForecast(
        total_cpus=totals.total_cpus,
        reserved_vcpus=totals.reserved_vcpus,
        total_memory_bytes=totals.total_memory_bytes,
        reserved_memory_bytes=totals.reserved_memory_bytes,
        avg_cpu_utilization_pct=round(utilization.cpu_pct, 2),
        avg_memory_utilization_pct=round(utilization.memory_pct, 2),
        estimated_remaining_small_vms=remaining,
        saturation_status=status,
    )


def generate_api_token() -> tuple[str, str, bytes]:
    """
    Mint a new Bearer API token, returning ``(plaintext_token, prefix, sha256_digest)``.
    """
    raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
    return raw, raw[:11], hash_api_token(raw)


def hash_api_token(token: str) -> bytes:
    """
    Hash a plaintext Bearer API token with SHA-256 for storage and constant-time DB lookup.

    :param token: Bearer token string.
    """
    return hashlib.sha256(token.encode("utf-8")).digest()


def compute_vm_cpu_percent(
    previous: tuple[int, int] | None,
    *,
    cpu_time_ns: int | None,
    sampled_at_unix_ms: int,
    vcpus: int,
) -> float:
    """
    Compute bounded guest CPU utilization percentage from two cumulative libvirt CPU time counters.

    :param previous: prior ``(sampled_at_unix_ms, cpu_time_ns)`` sample tuple, if any.
    :param cpu_time_ns: current cumulative guest CPU time in nanoseconds.
    :param sampled_at_unix_ms: timestamp of the current observation in Unix milliseconds.
    :param vcpus: allocated virtual CPU count used to normalize multi-vCPU guests into ``0..100%``.
    :return: Bounded guest CPU utilization percentage from two cumulative libvirt CPU time counters.
    """
    if previous is None or cpu_time_ns is None:
        return 0.0

    prev_ms, prev_cpu_ns = previous
    if sampled_at_unix_ms <= prev_ms or cpu_time_ns < prev_cpu_ns:
        return 0.0

    elapsed_ns = (sampled_at_unix_ms - prev_ms) * 1_000_000
    delta_cpu_ns = cpu_time_ns - prev_cpu_ns
    percent = (delta_cpu_ns / (elapsed_ns * max(1, vcpus))) * 100.0
    return round(min(100.0, max(0.0, percent)), 2)
