"""
Pure validation and payload-shaping helpers for the VM snapshot service.
"""

from typing import Final
from uuid import UUID

from virtbyte_backend.errors import InvalidRequestError
from virtbyte_backend.models import ManagedVm, OperationTask
from virtbyte_backend.schemas.snapshots import SnapshotAccepted
from virtbyte_backend.services.management import clean_reason
from virtbyte_contracts.commands import HardwareProfile

__all__ = [
    "MAX_NAME_LENGTH",
    "MAX_PER_VM",
    "MIB",
    "snapshot_config",
    "snapshot_description",
    "snapshot_existing",
    "snapshot_label",
]

MAX_PER_VM: Final[int] = 10
MAX_NAME_LENGTH: Final[int] = 128
MIB: Final[int] = 1 << 20


def snapshot_label(name: str) -> str:
    """
    Return a trimmed label, or refuse an empty or oversized one.

    :param name: the caller's text.
    :raises InvalidRequestError: if it is not 1 to 128 characters.
    :return: A trimmed label, or refuse an empty or oversized one.
    """
    label = name.strip()
    if not 1 <= len(label) <= MAX_NAME_LENGTH:
        raise InvalidRequestError("the name must be 1 to 128 characters")

    return label


def snapshot_description(description: str | None) -> str | None:
    """
    Return a trimmed description, or ``None`` if there is none.

    :param description: the caller's text.
    :raises InvalidRequestError: if it is longer than 512 characters.
    :return: A trimmed description, or ``None`` if there is none.
    """
    if description is None or not description.strip():
        return None

    return clean_reason(description)


def snapshot_config(vm: ManagedVm) -> dict[str, object]:
    """
    Capture what reverting must restore: the VM's size and hardware.

    :param vm: the stopped VM, with no pending change.
    """
    return {
        "vcpus": vm.vcpus,
        "memory_mib": vm.memory_bytes // MIB,
        "hardware": HardwareProfile.model_validate(vm.hardware or {}).model_dump(mode="json"),
    }


def snapshot_existing(task: OperationTask) -> SnapshotAccepted:
    """
    Rebuild the answer of an earlier identical create request.

    :param task: the task that request created.
    :return: The accepted snapshot operation and corresponding task.
    """
    snapshot_id = UUID(task.command["snapshot"]["snapshot_id"])
    return SnapshotAccepted.for_snapshot(task, snapshot_id, replayed=True)
