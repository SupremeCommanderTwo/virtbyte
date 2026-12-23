"""
Pure storage policy compliance evaluation helpers.
"""

from dataclasses import dataclass
from uuid import UUID

__all__ = ["DiskComplianceFacts", "DiskComplianceResult", "PolicyComplianceFacts", "evaluate_disk_compliance"]


@dataclass(frozen=True, slots=True)
class DiskComplianceResult:
    """
    Result of evaluating a virtual disk against its bound storage policy.
    """

    disk_id: UUID
    vm_id: UUID
    pool_id: UUID
    policy_id: UUID
    policy_name: str
    compliant: bool
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DiskComplianceFacts:
    """
    Identity, pool type and configured IOPS limits of a virtual disk.
    """

    disk_id: UUID
    vm_id: UUID
    pool_id: UUID
    pool_type: str
    read_iops: int | None
    write_iops: int | None


@dataclass(frozen=True, slots=True)
class PolicyComplianceFacts:
    """
    Storage policy identity, allowed pool types and required IOPS limits.
    """

    policy_id: UUID
    policy_name: str
    pool_types: list[str]
    read_iops: int | None
    write_iops: int | None


def evaluate_disk_compliance(disk: DiskComplianceFacts, policy: PolicyComplianceFacts) -> DiskComplianceResult:
    """
    Evaluate whether a virtual disk matches its assigned storage policy.

    :param disk: actual disk placement and configured IOPS limits.
    :param policy: required pool types and IOPS limits.
    """
    reasons: list[str] = []
    if policy.pool_types and disk.pool_type not in policy.pool_types:
        reasons.append(f"Pool type '{disk.pool_type}' is not in policy allowlist {policy.pool_types}")

    if policy.read_iops is not None and disk.read_iops != policy.read_iops:
        reasons.append(f"Read IOPS cap mismatch (disk={disk.read_iops}, policy={policy.read_iops})")

    if policy.write_iops is not None and disk.write_iops != policy.write_iops:
        reasons.append(f"Write IOPS cap mismatch (disk={disk.write_iops}, policy={policy.write_iops})")

    return DiskComplianceResult(
        disk_id=disk.disk_id,
        vm_id=disk.vm_id,
        pool_id=disk.pool_id,
        policy_id=policy.policy_id,
        policy_name=policy.policy_name,
        compliant=not reasons,
        reasons=tuple(reasons),
    )
