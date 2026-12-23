"""
Pure drift classifier and bounded repair planning matrix.
"""

from typing import cast

import pytest

from virtbyte_backend.domain.reconciliation import (
    DesiredVmState,
    DriftKind,
    ObservedVmState,
    RepairAction,
    assess_vm_drift,
)


@pytest.mark.parametrize(
    ("kwargs", "expected_drift", "expected_action", "expected_auto"),
    [
        (
            {
                "adopted": True,
                "deleted": False,
                "origin": "provisioned",
                "desired_power": "running",
                "desired_vcpus": 2,
                "desired_memory_bytes": 512,
                "observed_state": "running",
                "observed_vcpus": 2,
                "observed_memory_bytes": 512,
                "has_active_task": False,
            },
            None,
            RepairAction.NONE,
            False,
        ),
        (
            {
                "adopted": True,
                "deleted": False,
                "origin": "provisioned",
                "desired_power": "running",
                "desired_vcpus": 2,
                "desired_memory_bytes": 512,
                "observed_state": "stopped",
                "observed_vcpus": 2,
                "observed_memory_bytes": 512,
                "has_active_task": False,
            },
            DriftKind.POWER_MISMATCH,
            RepairAction.START,
            True,
        ),
        (
            {
                "adopted": True,
                "deleted": False,
                "origin": "provisioned",
                "desired_power": "stopped",
                "desired_vcpus": 2,
                "desired_memory_bytes": 512,
                "observed_state": "running",
                "observed_vcpus": 2,
                "observed_memory_bytes": 512,
                "has_active_task": False,
            },
            DriftKind.POWER_MISMATCH,
            RepairAction.SHUTDOWN,
            True,
        ),
        (
            {
                "adopted": True,
                "deleted": False,
                "origin": "provisioned",
                "desired_power": "running",
                "desired_vcpus": 2,
                "desired_memory_bytes": 512,
                "observed_state": None,
                "observed_vcpus": None,
                "observed_memory_bytes": None,
                "has_active_task": False,
            },
            DriftKind.MISSING_DOMAIN,
            RepairAction.REDEFINE,
            False,
        ),
        (
            {
                "adopted": True,
                "deleted": False,
                "origin": "adopted",
                "desired_power": "running",
                "desired_vcpus": 2,
                "desired_memory_bytes": 512,
                "observed_state": None,
                "observed_vcpus": None,
                "observed_memory_bytes": None,
                "has_active_task": False,
            },
            DriftKind.MISSING_DOMAIN,
            RepairAction.MANUAL,
            False,
        ),
        (
            {
                "adopted": True,
                "deleted": False,
                "origin": "provisioned",
                "desired_power": "stopped",
                "desired_vcpus": 4,
                "desired_memory_bytes": 1024,
                "observed_state": "stopped",
                "observed_vcpus": 2,
                "observed_memory_bytes": 1024,
                "has_active_task": False,
            },
            DriftKind.SIZE_MISMATCH,
            RepairAction.REDEFINE,
            False,
        ),
        (
            {
                "adopted": True,
                "deleted": False,
                "origin": "provisioned",
                "desired_power": "running",
                "desired_vcpus": 4,
                "desired_memory_bytes": 1024,
                "observed_state": "running",
                "observed_vcpus": 2,
                "observed_memory_bytes": 1024,
                "has_active_task": False,
            },
            DriftKind.SIZE_MISMATCH,
            RepairAction.MANUAL,
            False,
        ),
        (
            {
                "adopted": True,
                "deleted": True,
                "origin": "provisioned",
                "desired_power": "stopped",
                "desired_vcpus": 2,
                "desired_memory_bytes": 512,
                "observed_state": "stopped",
                "observed_vcpus": 2,
                "observed_memory_bytes": 512,
                "has_active_task": False,
            },
            DriftKind.UNEXPECTED_DOMAIN,
            RepairAction.CLEANUP,
            False,
        ),
        (
            {
                "adopted": True,
                "deleted": False,
                "origin": "provisioned",
                "desired_power": "running",
                "desired_vcpus": 2,
                "desired_memory_bytes": 512,
                "observed_state": None,
                "observed_vcpus": None,
                "observed_memory_bytes": None,
                "has_active_task": True,
            },
            None,
            RepairAction.NONE,
            False,
        ),
    ],
)
def test_drift_assessment_truth_table(
    kwargs: dict[str, object],
    expected_drift: DriftKind | None,
    expected_action: RepairAction,
    expected_auto: bool,
) -> None:
    desired = DesiredVmState(
        adopted=bool(kwargs["adopted"]),
        deleted=bool(kwargs["deleted"]),
        origin=str(kwargs["origin"]),
        power=str(kwargs["desired_power"]),
        vcpus=cast(int, kwargs["desired_vcpus"]),
        memory_bytes=cast(int, kwargs["desired_memory_bytes"]),
    )
    observed = ObservedVmState(
        cast(str | None, kwargs["observed_state"]),
        cast(int | None, kwargs["observed_vcpus"]),
        cast(int | None, kwargs["observed_memory_bytes"]),
    )
    assessment = assess_vm_drift(desired, observed, has_active_task=bool(kwargs["has_active_task"]))

    assert assessment.drift_kind == expected_drift
    assert assessment.repair_action == expected_action
    assert assessment.safe_to_auto_repair is expected_auto
