"""
Errors about virtual networks, IPAM allocations and security groups.
"""

from fastapi import status

from virtbyte_contracts import VirtbyteError

__all__ = [
    "ERRORS",
    "IpAllocationNotFoundError",
    "NetworkingConflictError",
    "SecurityGroupNotFoundError",
    "VirtualNetworkNotFoundError",
]


class VirtualNetworkNotFoundError(VirtbyteError):
    """
    No such virtual network.
    """


class IpAllocationNotFoundError(VirtbyteError):
    """
    No such IPAM allocation or floating IP.
    """


class SecurityGroupNotFoundError(VirtbyteError):
    """
    No such project security group.
    """


class NetworkingConflictError(VirtbyteError):
    """
    The requested networking resource conflicts with existing configuration.
    """


ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    VirtualNetworkNotFoundError: (status.HTTP_404_NOT_FOUND, "virtual network not found"),
    IpAllocationNotFoundError: (status.HTTP_404_NOT_FOUND, "IP allocation not found"),
    SecurityGroupNotFoundError: (status.HTTP_404_NOT_FOUND, "security group not found"),
    NetworkingConflictError: (status.HTTP_409_CONFLICT, None),
}
