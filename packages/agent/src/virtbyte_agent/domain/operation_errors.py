"""
Failures reported by guest, storage and screenshot operations.
"""

from virtbyte_contracts import VirtbyteError

__all__ = [
    "AgentOperationError",
    "CaptureTooLargeError",
    "HypervisorError",
    "InvalidOperationError",
    "OperationConflictError",
    "ResourceMissingError",
    "UnsupportedCaptureError",
    "UploadValidationError",
]


class AgentOperationError(VirtbyteError):
    """
    Operation failed with a client-facing explanation.
    """


class ResourceMissingError(AgentOperationError):
    """
    Requested device or guest is missing or disabled.
    """


class OperationConflictError(AgentOperationError):
    """
    The current guest state prevents this operation.
    """


class InvalidOperationError(AgentOperationError):
    """
    The operation inputs failed validation.
    """


class HypervisorError(AgentOperationError):
    """
    The hypervisor could not complete the request.
    """


class CaptureTooLargeError(AgentOperationError):
    """
    The captured image exceeds the size limit.
    """


class UnsupportedCaptureError(AgentOperationError):
    """
    The captured image has an unsupported format.
    """


class UploadValidationError(InvalidOperationError):
    """
    The uploaded bytes do not match the declared content.
    """
