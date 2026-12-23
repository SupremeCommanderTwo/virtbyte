"""
Enriched QEMU Guest Agent inspection helpers for OS identity, users, time, and vCPU state.
"""

import time
from collections.abc import Mapping

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.errors import LibvirtPyError
from libvirtpy.xml.domain import Domain

from virtbyte_contracts.guest_device import (
    GuestOsInfo,
    GuestTimeInfo,
    GuestUserSession,
    GuestVcpuInfo,
)

__all__ = ["GuestDetails", "collect_guest_details", "parse_guest_vcpus"]

GuestDetails = tuple[
    str | None,
    str | None,
    GuestOsInfo | None,
    list[GuestUserSession],
    GuestTimeInfo | None,
    GuestVcpuInfo | None,
]


async def collect_guest_details(client: AsyncLibvirtClient, domain: Domain) -> GuestDetails:
    """
    Collect optional QGA OS info, hostname, timezone, users, RTC clock and vCPUs gracefully.

    Older QEMU Guest Agent versions may omit individual RPCs; unsupported calls
    degrade to ``None``/empty lists rather than failing basic interface/fs inspection.

    :param client: connected libvirt client.
    :param domain: active libvirt domain model.
    """
    info = await _safe_guest_info(client, domain)
    hostname = _str_field(info, "hostname") or await _safe_hostname(client, domain)
    timezone = _str_field(info, "timezone.name")
    os_info = _parse_os_info(info)

    users = _parse_users(info)
    guest_time = await _safe_guest_time(client, domain)
    vcpus = await _safe_guest_vcpus(client, domain)
    return hostname, timezone, os_info, users, guest_time, vcpus


def parse_guest_vcpus(raw: Mapping[str, object]) -> GuestVcpuInfo:
    """
    Convert ``get_domain_guest_vcpus`` typed parameters into ``GuestVcpuInfo``.

    :param raw: raw libvirt typed-parameter dictionary.
    """
    online = _str_field(raw, "online")
    offlinable = _str_field(raw, "offlinable")
    return GuestVcpuInfo(online=online, offlinable=offlinable)


async def _safe_guest_info(client: AsyncLibvirtClient, domain: Domain) -> Mapping[str, object]:
    """
    Invoke ``get_domain_guest_info`` returning an empty mapping if unsupported.

    :param client: libvirt client.
    :param domain: target domain.
    """
    try:
        return await client.get_domain_guest_info(domain)
    except LibvirtPyError:
        return {}


async def _safe_hostname(client: AsyncLibvirtClient, domain: Domain) -> str | None:
    """
    Invoke ``get_domain_hostname`` returning ``None`` if unsupported.

    :param client: libvirt client.
    :param domain: target domain.
    """
    try:
        raw = await client.get_domain_hostname(domain)
    except LibvirtPyError:
        return None

    text = raw.strip()
    return text or None


async def _safe_guest_time(client: AsyncLibvirtClient, domain: Domain) -> GuestTimeInfo | None:
    """
    Read guest RTC timestamp and compute offset vs host UTC clock.

    :param client: libvirt client.
    :param domain: target domain.
    :return: Guest RTC timestamp and compute offset vs host UTC clock.
    """
    try:
        ret = await client.get_domain_time(domain)
    except LibvirtPyError:
        return None

    guest_ms = int(ret.seconds) * 1000 + int(ret.nseconds) // 1_000_000
    host_ms = int(time.time() * 1000)
    return GuestTimeInfo(guest_unix_ms=guest_ms, host_unix_ms=host_ms, offset_ms=guest_ms - host_ms)


async def _safe_guest_vcpus(client: AsyncLibvirtClient, domain: Domain) -> GuestVcpuInfo | None:
    """
    Read online/offlinable guest vCPU masks returning ``None`` if unsupported.

    :param client: libvirt client.
    :param domain: target domain.
    :return: Online/offlinable guest vCPU masks returning ``None`` if unsupported.
    """
    try:
        raw = await client.get_domain_guest_vcpus(domain)
    except LibvirtPyError:
        return None

    return parse_guest_vcpus(raw)


def _str_field(mapping: Mapping[str, object], key: str) -> str | None:
    """
    Extract a stripped non-empty string value from ``mapping`` when present.

    :param mapping: source attribute map.
    :param key: key to extract.
    """
    value = mapping.get(key)
    if value is None:
        return None

    text = str(value).strip()
    return text or None


def _parse_os_info(info: Mapping[str, object]) -> GuestOsInfo | None:
    """
    Extract OS identity fields from ``get_domain_guest_info`` output.

    :param info: typed-parameter dictionary.
    """
    name = _str_field(info, "os.name")
    pretty = _str_field(info, "os.pretty-name")
    version = _str_field(info, "os.version") or _str_field(info, "os.version-id")
    kernel = _str_field(info, "os.kernel-release")
    machine = _str_field(info, "os.machine")

    if not any((name, pretty, version, kernel, machine)):
        return None

    return GuestOsInfo(name=name, pretty_name=pretty, version=version, kernel_release=kernel, machine=machine)


def _parse_users(info: Mapping[str, object]) -> list[GuestUserSession]:
    """
    Extract active OS user sessions from ``get_domain_guest_info`` typed keys.

    :param info: typed-parameter dictionary.
    """
    raw_count = info.get("user.count")
    if not isinstance(raw_count, int) or raw_count <= 0:
        return []

    sessions: list[GuestUserSession] = []
    for idx in range(min(raw_count, 32)):
        username = _str_field(info, f"user.{idx}.name")
        if username is None:
            continue

        domain = _str_field(info, f"user.{idx}.domain")
        raw_login = info.get(f"user.{idx}.login-time")
        login_ms = int(raw_login) if isinstance(raw_login, (int, float)) else None
        sessions.append(GuestUserSession(username=username, domain=domain, login_time_unix_ms=login_ms))

    return sessions
