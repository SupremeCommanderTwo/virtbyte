"""
Pure IPAM host selection and IPv4 address pool validation.
"""

from ipaddress import IPv4Address, IPv4Network

__all__ = ["InvalidIpRequestError", "IpPoolExhaustedError", "select_ip_from_cidr"]


class IpPoolExhaustedError(ValueError):
    """
    No free IPv4 host address remains in the network CIDR.
    """


class InvalidIpRequestError(ValueError):
    """
    The requested IPv4 address is unusable or already allocated.
    """


def select_ip_from_cidr(
    cidr: str,
    *,
    gateway_ip: str | None,
    allocated: set[str],
    requested_ip: str | None = None,
) -> str:
    """
    Validate a requested IPv4 address or pick the lowest unallocated usable host in ``cidr``.

    :param cidr: IPv4 CIDR prefix of the virtual network.
    :param gateway_ip: optional reserved gateway IP to exclude.
    :param allocated: already-assigned IPv4 strings in the same network.
    :param requested_ip: optional explicit IPv4 string requested by the caller.
    :raises InvalidIpRequestError: if ``requested_ip`` is malformed, reserved or taken.
    :raises IpPoolExhaustedError: if auto-allocation finds no remaining host IP.
    """
    network = IPv4Network(cidr, strict=False)
    reserved = set(allocated)
    if gateway_ip is not None:
        reserved.add(gateway_ip)
    else:
        first_host = next(network.hosts(), None)
        if first_host is not None:
            reserved.add(str(first_host))

    if requested_ip is not None:
        try:
            candidate = IPv4Address(requested_ip)
        except ValueError as error:
            raise InvalidIpRequestError(f"invalid IPv4 address: {requested_ip}") from error

        unusable = candidate not in network or candidate in (network.network_address, network.broadcast_address)
        if unusable:
            raise InvalidIpRequestError(f"IP address {requested_ip} is not a usable host in {cidr}")

        if str(candidate) in reserved:
            raise InvalidIpRequestError(f"IP address {requested_ip} is already reserved or allocated")

        return str(candidate)

    for host in network.hosts():
        text = str(host)
        if text not in reserved:
            return text

    raise IpPoolExhaustedError(f"no free addresses left in {cidr}")
