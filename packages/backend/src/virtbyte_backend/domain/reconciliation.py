"""
Pure domain decisions for desired-vs-observed VM drift detection and safe repair planning.
"""

from dataclasses import dataclass
from enum import StrEnum

__all__ = ["DesiredVmState", "DriftKind", "ObservedVmState", "ReconcileAssessment", "RepairAction", "assess_vm_drift"]


class DriftKind(StrEnum):
    """
    Categories of discrepancy between persisted VM intent and hypervisor observations.
    """

    POWER_MISMATCH = "POWER_MISMATCH"
    MISSING_DOMAIN = "MISSING_DOMAIN"
    SIZE_MISMATCH = "SIZE_MISMATCH"
    UNEXPECTED_DOMAIN = "UNEXPECTED_DOMAIN"


class RepairAction(StrEnum):
    """
    Bounded action derived from a detected drift condition.
    """

    NONE = "none"
    START = "start"
    SHUTDOWN = "shutdown"
    REDEFINE = "redefine"
    CLEANUP = "cleanup"
    MANUAL = "manual"


@dataclass(frozen=True, slots=True)
class ReconcileAssessment:
    """
    Result of comparing one managed VM's intent against the latest hypervisor scan.
    """

    drift_kind: DriftKind | None
    repair_action: RepairAction
    safe_to_auto_repair: bool
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class DesiredVmState:
    """
    Persisted lifecycle and resource intent of a managed VM.
    """

    adopted: bool
    deleted: bool
    origin: str
    power: str
    vcpus: int
    memory_bytes: int


@dataclass(frozen=True, slots=True)
class ObservedVmState:
    """
    Latest power and resource observations for a domain.
    """

    state: str | None
    vcpus: int | None
    memory_bytes: int | None


def assess_vm_drift(
    desired: DesiredVmState, observed: ObservedVmState, *, has_active_task: bool
) -> ReconcileAssessment:
    """
    Judge whether one managed VM has drifted from its recorded intent and how to repair it.

    :param desired: recorded lifecycle and resource intent.
    :param observed: latest hypervisor state, including absent fields.
    :param has_active_task: whether an unfinished task already owns the VM.
    """
    if has_active_task:
        return ReconcileAssessment(None, RepairAction.NONE, False)

    if desired.deleted:
        if observed.state is None:
            return ReconcileAssessment(None, RepairAction.NONE, False)

        action = RepairAction.CLEANUP if desired.origin == "provisioned" else RepairAction.MANUAL
        return ReconcileAssessment(
            DriftKind.UNEXPECTED_DOMAIN,
            action,
            False,
            "domain is still present on hypervisor after VM deletion",
        )

    if not desired.adopted:
        return ReconcileAssessment(None, RepairAction.NONE, False)

    if observed.state is None:
        return ReconcileAssessment(
            DriftKind.MISSING_DOMAIN,
            RepairAction.REDEFINE if desired.origin == "provisioned" else RepairAction.MANUAL,
            False,
            "managed domain is missing from fresh hypervisor scan",
        )

    power = _power_assessment(desired.power, observed.state)
    if power is not None:
        return power

    if observed.vcpus != desired.vcpus or observed.memory_bytes != desired.memory_bytes:
        can_redefine = desired.origin == "provisioned" and observed.state == "stopped"
        return ReconcileAssessment(
            DriftKind.SIZE_MISMATCH,
            RepairAction.REDEFINE if can_redefine else RepairAction.MANUAL,
            False,
            "observed vCPU or memory size differs from desired VM intent",
        )

    return ReconcileAssessment(None, RepairAction.NONE, False)


def _power_assessment(desired_power: str, observed_state: str) -> ReconcileAssessment | None:
    """
    Detect desired-vs-observed power state divergence.

    :param desired_power: persisted desired power intent.
    :param observed_state: observed runtime power state.
    """
    if desired_power == "running" and observed_state == "stopped":
        return ReconcileAssessment(
            DriftKind.POWER_MISMATCH,
            RepairAction.START,
            True,
            "desired power is running but guest was observed stopped",
        )

    if desired_power == "stopped" and observed_state in ("running", "paused"):
        return ReconcileAssessment(
            DriftKind.POWER_MISMATCH,
            RepairAction.SHUTDOWN,
            True,
            f"desired power is stopped but guest was observed {observed_state}",
        )

    return None
