"""
Pure domain validation and rendering helpers for Content Libraries and OS Customization Specifications.
"""

import re
from ipaddress import IPv4Address, IPv4Interface
from typing import Final
from urllib.parse import urlparse

from virtbyte_backend.errors import ContentLibrarySyncError
from virtbyte_backend.models import CustomizationSpec
from virtbyte_contracts.commands import CloudInitNetworkSpec, CloudInitSpec

__all__ = [
    "render_cloud_init",
    "render_hostname",
    "validate_static_network",
    "validate_subscription_url",
]

MAX_HOSTNAME_LENGTH: Final[int] = 63


def validate_subscription_url(url: str) -> str:
    """
    Validate that a remote content library subscription or item URL uses HTTPS and a host.

    :param url: submitted feed or artifact URL.
    :raises ContentLibrarySyncError: if the URL scheme or host is invalid.
    """
    trimmed = url.strip()
    parsed = urlparse(trimmed)
    valid_https = parsed.scheme == "https" and bool(parsed.netloc) and bool(parsed.hostname)
    if not valid_https:
        raise ContentLibrarySyncError("library URL must use https:// with a valid hostname")

    return trimmed


def render_hostname(pattern: str, vm_name: str) -> str:
    """
    Expand ``{name}`` inside ``pattern`` into a normalized RFC-1123 lowercase hostname.

    :param pattern: hostname template pattern, e.g. ``web-{name}``.
    :param vm_name: deployed VM name.
    """
    raw = pattern.replace("{name}", vm_name).lower()
    cleaned = "".join(ch if ch.isalnum() or ch == "-" else "-" for ch in raw).strip("-")
    cleaned = re.sub(r"-+", "-", cleaned)

    trimmed = cleaned[:MAX_HOSTNAME_LENGTH].strip("-")
    if not trimmed:
        return "vm"

    return trimmed


def validate_static_network(
    *,
    dhcp4: bool,
    ipv4_cidr: str | None,
    gateway4: str | None,
    nameservers: list[str],
) -> CloudInitNetworkSpec | None:
    """
    Validate static IPv4 settings and return a typed ``CloudInitNetworkSpec`` when configured.

    :param dhcp4: whether interface uses DHCPv4.
    :param ipv4_cidr: static IPv4 CIDR address when ``dhcp4`` is ``False``.
    :param gateway4: default IPv4 gateway address.
    :param nameservers: DNS resolver IPv4 addresses.
    :raises ValueError: when static IP settings are malformed or inconsistent.
    """
    if dhcp4:
        return None

    if not ipv4_cidr:
        raise ValueError("ipv4_cidr is required when dhcp4 is disabled")

    IPv4Interface(ipv4_cidr)
    if gateway4 is not None:
        IPv4Address(gateway4)

    for ns in nameservers:
        IPv4Address(ns)

    return CloudInitNetworkSpec(
        dhcp4=False,
        addresses=[ipv4_cidr],
        gateway4=gateway4,
        nameservers=list(nameservers),
    )


def render_cloud_init(
    spec: CustomizationSpec,
    vm_name: str,
    *,
    fallback_ssh_keys: list[str] | None = None,
) -> CloudInitSpec:
    """
    Materialize a typed ``CloudInitSpec`` for ``vm_name`` from an OS Customization Specification.

    :param spec: stored customization specification row.
    :param vm_name: provisioned or cloned VM name.
    :param fallback_ssh_keys: optional SSH public keys if the spec omits keys.
    :raises ValueError: when no Ed25519 SSH key or valid network configuration is available.
    """
    keys = list(spec.ssh_authorized_keys or fallback_ssh_keys or [])
    if not keys:
        raise ValueError("customization specification requires at least one Ed25519 SSH key")

    network = validate_static_network(
        dhcp4=spec.dhcp4,
        ipv4_cidr=spec.ipv4_cidr,
        gateway4=spec.gateway4,
        nameservers=list(spec.nameservers or []),
    )
    hostname = render_hostname(spec.hostname_pattern, vm_name)
    return CloudInitSpec(
        hostname=hostname,
        username=spec.username,
        ssh_authorized_keys=keys,
        network=network,
        timezone=spec.timezone,
        dns_domain=spec.dns_domain,
        ntp_servers=list(spec.ntp_servers or []),
        packages=list(spec.packages or []),
    )
