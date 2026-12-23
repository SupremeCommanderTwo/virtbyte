"""
Pure domain evaluator for vLCM-style cluster host compliance against a desired host profile baseline.
"""

from collections.abc import Collection
from dataclasses import dataclass
from uuid import UUID

__all__ = ["HostBaseline", "HostComplianceInput", "HostDriftResult", "evaluate_host_compliance"]


@dataclass(frozen=True, slots=True)
class HostBaseline:
    """
    Desired cluster configuration baseline every member host should satisfy.
    """

    require_kvm: bool
    required_pools: tuple[str, ...]
    required_networks: tuple[str, ...]
    required_capabilities: tuple[str, ...]
    max_pending_security_patches: int


@dataclass(frozen=True, slots=True)
class HostComplianceInput:
    """
    Observed snapshot of one hypervisor host fed into compliance evaluation.
    """

    node_id: UUID
    node_name: str
    status: str
    maintenance: bool
    kvm_accessible: bool
    active_pools: Collection[str]
    active_networks: Collection[str]
    capabilities: Collection[str]
    pending_security_patches: int
    patch_check_known: bool


@dataclass(frozen=True, slots=True)
class HostDriftResult:
    """
    Compliance verdict and individual drift items for one cluster node.
    """

    node_id: UUID
    node_name: str
    compliant: bool
    needs_patching: bool
    drift_reasons: tuple[str, ...]


def evaluate_host_compliance(baseline: HostBaseline, host: HostComplianceInput) -> HostDriftResult:
    """
    Evaluate a single node's observed state against ``baseline`` without DB or agent side effects.

    :param baseline: desired cluster baseline profile.
    :param host: observed node snapshot.
    """
    reasons: list[str] = []
    needs_patching = False

    if host.status not in ("online", "active"):
        reasons.append(f"node status is '{host.status}' (expected online)")

    if baseline.require_kvm and not host.kvm_accessible:
        reasons.append("KVM acceleration (/dev/kvm) not accessible")

    for required, observed, label in (
        (baseline.required_pools, host.active_pools, "active storage pool"),
        (baseline.required_networks, host.active_networks, "active network"),
        (baseline.required_capabilities, host.capabilities, "agent capability"),
    ):
        observed_set = set(observed)
        reasons.extend(f"missing {label} '{item}'" for item in required if item not in observed_set)

    exceeds_patches = host.patch_check_known and host.pending_security_patches > baseline.max_pending_security_patches
    if exceeds_patches:
        needs_patching = True
        reasons.append(
            f"{host.pending_security_patches} pending security updates "
            f"exceed limit {baseline.max_pending_security_patches}"
        )

    return HostDriftResult(
        node_id=host.node_id,
        node_name=host.node_name,
        compliant=len(reasons) == 0,
        needs_patching=needs_patching,
        drift_reasons=tuple(reasons),
    )
