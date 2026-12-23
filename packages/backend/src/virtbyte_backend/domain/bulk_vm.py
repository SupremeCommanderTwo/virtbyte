"""
Shared operations for VM batches.
"""

from typing import Literal, assert_never

__all__ = ["BulkVmOperation", "effective_power", "required_permission"]

BulkVmOperation = Literal["start", "shutdown", "force_stop", "snapshot"]


def required_permission(operation: BulkVmOperation) -> str:
    """
    Return the permission checked against each target VM.

    :param operation: requested VM action.
    :return: The permission checked against each target VM.
    """
    match operation:
        case "start" | "shutdown":
            return "vm.operate"
        case "force_stop":
            return "vm.force_stop"
        case "snapshot":
            return "vm.snapshot"

    assert_never(operation)


def effective_power(state: str | None, desired: str) -> str:
    """
    Prefer observed power and fall back to the last intent when unavailable.

    :param state: last observation.
    :param desired: VM power intent.
    """
    if state is not None:
        return str(state)

    return "running" if desired == "running" else "stopped"
