"""
Machine inventory and utilization of the host the agent runs on.
"""

import os
import platform
import time
from pathlib import Path
from typing import Final

import psutil

from virtbyte_contracts.observation import (
    MAX_LISTED_ITEMS,
    FilesystemObservation,
    HostObservation,
    InterfaceObservation,
)

__all__ = ["collect_host"]

KVM_DEVICE = Path("/dev/kvm")
CPUINFO = Path("/proc/cpuinfo")
OS_RELEASE = Path("/etc/os-release")
# A scrape must not wait on a hung network filesystem.
USAGE_SAMPLE_SECONDS: Final[float] = 0.2


def collect_host() -> HostObservation:
    """
    Read the host's inventory and utilization.

    This blocks for a fraction of a second; call it from a worker thread.

    :raises OSError: if a required system file cannot be read.
    :return: The host's inventory and utilization.
    """
    memory = psutil.virtual_memory()
    return HostObservation(
        hostname=platform.node() or "unknown",
        os=_operating_system(),
        kernel=platform.release(),
        architecture=platform.machine(),
        cpu_model=_cpu_model(),
        logical_cpus=psutil.cpu_count(logical=True) or os.cpu_count() or 1,
        physical_cores=psutil.cpu_count(logical=False),
        cpu_usage_percent=psutil.cpu_percent(interval=USAGE_SAMPLE_SECONDS),
        memory_total_bytes=memory.total,
        memory_available_bytes=min(memory.available, memory.total),
        uptime_seconds=_uptime_seconds(),
        kvm_present=KVM_DEVICE.exists(),
        kvm_accessible=os.access(KVM_DEVICE, os.R_OK | os.W_OK),
        filesystems=_filesystems(),
        interfaces=_interfaces(),
    )


def _operating_system() -> str:
    """
    Return the distribution's pretty name, or the kernel name as a fallback.

    :return: The distribution's pretty name, or the kernel name as a fallback.
    """
    try:
        text = OS_RELEASE.read_text(encoding="utf-8")
    except OSError:
        return platform.system()
    for line in text.splitlines():
        if line.startswith("PRETTY_NAME="):
            return line.partition("=")[2].strip().strip('"')[:512]
    return platform.system()


def _cpu_model() -> str:
    """
    Return the CPU model name reported by the kernel.

    :return: The CPU model name reported by the kernel.
    """
    try:
        text = CPUINFO.read_text(encoding="utf-8")
    except OSError:
        return platform.processor() or "unknown"
    for line in text.splitlines():
        if line.startswith("model name"):
            return line.partition(":")[2].strip()[:512]
    return platform.processor() or "unknown"


def _uptime_seconds() -> int:
    """
    Return the seconds since the host booted.

    :return: The seconds since the host booted.
    """
    return max(0, int(time.time() - psutil.boot_time()))


def _filesystems() -> list[FilesystemObservation]:
    """
    Return the real, readable filesystems, at most the contract's limit.

    :return: The real, readable filesystems, at most the contract's limit.
    """
    observed = []
    for partition in psutil.disk_partitions(all=False):
        try:
            usage = psutil.disk_usage(partition.mountpoint)
        except OSError:
            continue

        observed.append(
            FilesystemObservation(
                mount_point=partition.mountpoint, total_bytes=usage.total, available_bytes=min(usage.free, usage.total)
            )
        )
    return observed[:MAX_LISTED_ITEMS]


def _interfaces() -> list[InterfaceObservation]:
    """
    Return the traffic counters of every interface, at most the contract's limit.

    :return: The traffic counters of every interface, at most the contract's limit.
    """
    counters = psutil.net_io_counters(pernic=True)
    return [
        InterfaceObservation(name=name[:512], received_bytes=nic.bytes_recv, transmitted_bytes=nic.bytes_sent)
        for name, nic in sorted(counters.items())
    ][:MAX_LISTED_ITEMS]
