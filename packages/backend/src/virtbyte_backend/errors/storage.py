"""
Errors for host storage pool management, storage policies, ISO library, disk moves and OVA export/import.
"""

__all__ = [
    "ERRORS",
    "DatastoreClusterConflictError",
    "DatastoreClusterNotFoundError",
    "DiskMoveError",
    "HostPoolNotFoundError",
    "IsoNotFoundError",
    "IsoStateError",
    "OvaExportNotFoundError",
    "OvaImportError",
    "StoragePolicyExistsError",
    "StoragePolicyMismatchError",
    "StoragePolicyNotFoundError",
]


class HostPoolNotFoundError(Exception):
    """
    A requested host storage pool does not exist.
    """


class DatastoreClusterNotFoundError(Exception):
    """
    A requested datastore cluster or member/rule/recommendation does not exist.
    """


class DatastoreClusterConflictError(Exception):
    """
    A datastore cluster operation conflicts with existing names, memberships, or state.
    """


class StoragePolicyNotFoundError(Exception):
    """
    A requested storage policy does not exist.
    """


class StoragePolicyExistsError(Exception):
    """
    A storage policy with that name already exists.
    """


class StoragePolicyMismatchError(Exception):
    """
    A storage pool does not satisfy the storage policy requirements.
    """


class IsoNotFoundError(Exception):
    """
    A requested ISO image does not exist in this project.
    """


class IsoStateError(Exception):
    """
    An ISO image is not ready for attachment or modification.
    """


class DiskMoveError(Exception):
    """
    An offline disk move between pools cannot be queued cleanly.
    """


class OvaExportNotFoundError(Exception):
    """
    A requested OVA export archive does not exist.
    """


class OvaImportError(Exception):
    """
    An uploaded OVA archive is malformed, unsafe or rejected.
    """


ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    HostPoolNotFoundError: (404, "storage pool not found"),
    DatastoreClusterNotFoundError: (404, "datastore cluster resource not found"),
    DatastoreClusterConflictError: (409, None),
    StoragePolicyNotFoundError: (404, "storage policy not found"),
    StoragePolicyExistsError: (409, "that storage policy name is in use"),
    StoragePolicyMismatchError: (409, "storage pool does not match storage policy: {error}"),
    IsoNotFoundError: (404, "ISO image not found"),
    IsoStateError: (409, "ISO image is in state {error}"),
    DiskMoveError: (409, "cannot move disk: {error}"),
    OvaExportNotFoundError: (404, "OVA export not found"),
    OvaImportError: (422, "invalid OVA archive: {error}"),
}
