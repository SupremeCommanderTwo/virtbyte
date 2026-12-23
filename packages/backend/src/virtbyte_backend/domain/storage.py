"""
Pure storage policy compatibility helpers and re-exported safe OVA archive parser.
"""

from virtbyte_contracts.commands import HardwareProfile
from virtbyte_contracts.ova import MAX_OVA_BYTES, MAX_OVF_BYTES, OvaExtractResult, parse_ova_archive
from virtbyte_contracts.storage import DiskCacheKind, DiskDiscardKind

__all__ = [
    "MAX_OVA_BYTES",
    "MAX_OVF_BYTES",
    "OvaExtractResult",
    "apply_policy_defaults",
    "parse_ova_archive",
    "pool_matches_policy",
]


def pool_matches_policy(pool_type: str, allowed_types: list[str]) -> bool:
    """
    Tell whether ``pool_type`` satisfies the policy's allowed storage pool backends.

    :param pool_type: observed libvirt storage pool type (e.g. ``dir``, ``netfs``).
    :param allowed_types: pool types permitted by the storage policy.
    """
    return not allowed_types or pool_type in allowed_types


def apply_policy_defaults(
    hardware: HardwareProfile,
    *,
    disk_cache: DiskCacheKind | None,
    disk_discard: DiskDiscardKind | None,
) -> HardwareProfile:
    """
    Fill unset disk cache/discard defaults on ``hardware`` from a storage policy.

    :param hardware: VM hardware profile.
    :param disk_cache: policy default cache mode, if any.
    :param disk_discard: policy default discard mode, if any.
    """
    updates: dict[str, object] = {}
    if disk_cache is not None and hardware.disk_cache == "default":
        updates["disk_cache"] = disk_cache

    if disk_discard is not None and hardware.disk_discard == "default":
        updates["disk_discard"] = disk_discard

    return hardware.model_copy(update=updates) if updates else hardware
