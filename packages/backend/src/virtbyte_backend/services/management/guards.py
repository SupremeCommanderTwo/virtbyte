"""
Shared VM state, confirmation name, and force-stop reason validation helpers.
"""

from typing import Final

from virtbyte_backend.errors import ConfirmationError, InvalidRequestError, NotManagedError, VmNotAdoptedError
from virtbyte_backend.models import ManagedVm

__all__ = ["MAX_REASON_LENGTH", "clean_reason", "require_live", "require_name"]

MAX_REASON_LENGTH: Final[int] = 512


def clean_reason(reason: str) -> str:
    """
    Return a trimmed reason, or refuse an empty or oversized one.

    :param reason: the caller's text.
    :raises InvalidRequestError: if it is not 1 to 512 characters.
    :return: A trimmed reason, or refuse an empty or oversized one.
    """
    trimmed = reason.strip()
    if not 1 <= len(trimmed) <= MAX_REASON_LENGTH:
        raise InvalidRequestError("the reason must be 1 to 512 characters")

    return trimmed


def require_live(vm: ManagedVm) -> None:
    """
    Require a platform-created, bound, not deleted VM.

    :param vm: the VM.
    :raises NotManagedError: if it is adopted, deleted or not provisioned by us.
    :raises VmNotAdoptedError: if its provisioning has not completed.
    """
    if vm.origin != "provisioned" or vm.deleted_at is not None:
        raise NotManagedError(str(vm.id))

    if not vm.adopted:
        raise VmNotAdoptedError(str(vm.id))


def require_name(vm: ManagedVm, typed: str) -> None:
    """
    Require the typed confirmation to equal the VM's shown name exactly.

    :param vm: the VM.
    :param typed: what the user typed.
    :raises ConfirmationError: if it differs.
    """
    if typed != (vm.display_name or vm.name):
        raise ConfirmationError(str(vm.id))
