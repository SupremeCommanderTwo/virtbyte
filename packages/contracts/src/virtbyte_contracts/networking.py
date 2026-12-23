"""
Additive wire models for host virtual networks, bridges, VLANs, and libvirt security groups.
"""

from ipaddress import IPv4Address, IPv4Interface, IPv4Network
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

__all__ = [
    "BondMode",
    "FloatingIpSyncSpec",
    "HostBondCreateSpec",
    "HostBondResult",
    "HostNetworkResult",
    "NetworkForwardMode",
    "SecurityGroupSpec",
    "SecurityProtocol",
    "SecurityRuleAction",
    "SecurityRuleDirection",
    "SecurityRuleSpec",
    "VdsPortGroupSpec",
    "VirtualNetworkCreateSpec",
]

type BondMode = Literal[
    "balance-rr", "active-backup", "balance-xor", "broadcast", "802.3ad", "balance-tlb", "balance-alb"
]
type NetworkForwardMode = Literal["nat", "isolated", "bridge", "route", "open"]
type SecurityRuleDirection = Literal["in", "out"]
type SecurityRuleAction = Literal["accept", "drop"]
type SecurityProtocol = Literal["all", "tcp", "udp", "icmp"]

NET_NAME = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
IFACE_NAME = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,14}$")]


class _NetMessage(BaseModel):
    """
    Base for networking contracts: frozen and strict on extra fields.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")


class VdsPortGroupSpec(_NetMessage):
    """
    One distributed switch port group defining VLAN tagging/trunking, QoS shaping, and RX filter trust.
    """

    name: NET_NAME
    default: bool = False
    vlan_id: Annotated[int, Field(ge=1, le=4094)] | None = None
    trunk_vlan_ids: list[Annotated[int, Field(ge=1, le=4094)]] = Field(default_factory=list)
    native_vlan_id: Annotated[int, Field(ge=1, le=4094)] | None = None
    inbound_average_kbps: Annotated[int, Field(ge=0)] | None = None
    inbound_peak_kbps: Annotated[int, Field(ge=0)] | None = None
    inbound_burst_kib: Annotated[int, Field(ge=0)] | None = None
    outbound_average_kbps: Annotated[int, Field(ge=0)] | None = None
    outbound_peak_kbps: Annotated[int, Field(ge=0)] | None = None
    outbound_burst_kib: Annotated[int, Field(ge=0)] | None = None
    trust_guest_rx_filters: bool | None = None

    @model_validator(mode="after")
    def _validate_portgroup(self) -> Self:
        """
        Validate VLAN access vs trunk consistency and QoS average/peak ordering.

        :raises ValueError: if access and trunk VLANs overlap, peak < average, or native VLAN is outside trunk.
        """
        if self.vlan_id is not None and self.trunk_vlan_ids:
            raise ValueError("vlan_id and trunk_vlan_ids cannot both be set")

        if self.native_vlan_id is not None and self.native_vlan_id not in self.trunk_vlan_ids:
            raise ValueError("native_vlan_id must belong to trunk_vlan_ids")

        if len(set(self.trunk_vlan_ids)) != len(self.trunk_vlan_ids):
            raise ValueError("trunk_vlan_ids must be unique")

        bad_in = (
            self.inbound_average_kbps is not None
            and self.inbound_peak_kbps is not None
            and self.inbound_peak_kbps < self.inbound_average_kbps
        )
        if bad_in:
            raise ValueError("inbound_peak_kbps cannot be lower than inbound_average_kbps")

        bad_out = (
            self.outbound_average_kbps is not None
            and self.outbound_peak_kbps is not None
            and self.outbound_peak_kbps < self.outbound_average_kbps
        )
        if bad_out:
            raise ValueError("outbound_peak_kbps cannot be lower than outbound_average_kbps")

        return self


class VirtualNetworkCreateSpec(_NetMessage):
    """
    Specification for defining or updating a libvirt virtual network on a host.
    """

    name: NET_NAME
    forward_mode: NetworkForwardMode = "isolated"
    bridge_name: IFACE_NAME | None = None
    vlan_id: Annotated[int, Field(ge=1, le=4094)] | None = None
    mtu: Annotated[int, Field(ge=576, le=9216)] | None = None
    virtualport_type: Literal["openvswitch"] | None = None
    trust_guest_rx_filters: bool | None = None
    portgroups: list[VdsPortGroupSpec] = Field(default_factory=list)
    cidr: str | None = None
    gateway_ip: str | None = None
    dhcp_start: str | None = None
    dhcp_end: str | None = None
    autostart: bool = True

    @model_validator(mode="after")
    def _validate_addressing(self) -> Self:
        """
        Verify CIDR, gateway and DHCP range fall within valid IPv4 bounds.

        :raises ValueError: if addressing fields conflict.
        """
        if self.forward_mode == "bridge" and not self.bridge_name:
            raise ValueError("bridge forward mode requires bridge_name")
        if self.cidr is None:
            if any(v is not None for v in (self.gateway_ip, self.dhcp_start, self.dhcp_end)):
                raise ValueError("gateway and DHCP range require cidr")
            return self

        network = IPv4Network(self.cidr, strict=False)
        if network.prefixlen > 30:
            raise ValueError("network prefix must be /30 or larger")
        gw = IPv4Address(self.gateway_ip) if self.gateway_ip else None
        if gw is not None and gw not in network:
            raise ValueError("gateway_ip must belong to cidr")

        if (self.dhcp_start is None) != (self.dhcp_end is None):
            raise ValueError("dhcp_start and dhcp_end must be set together")
        if self.dhcp_start is not None and self.dhcp_end is not None:
            start, end = IPv4Address(self.dhcp_start), IPv4Address(self.dhcp_end)
            if start not in network or end not in network or int(start) > int(end):
                raise ValueError("invalid DHCP address range within cidr")
        return self


class HostNetworkResult(_NetMessage):
    """
    Reported libvirt virtual network state after agent reconciliation or creation.
    """

    network_uuid: UUID
    name: str
    bridge: str | None = None
    forward_mode: str | None = None
    active: bool


class SecurityRuleSpec(_NetMessage):
    """
    One directional packet rule compiled into a libvirt nwfilter entry.
    """

    direction: SecurityRuleDirection
    action: SecurityRuleAction
    protocol: SecurityProtocol = "all"
    port_start: Annotated[int, Field(ge=1, le=65535)] | None = None
    port_end: Annotated[int, Field(ge=1, le=65535)] | None = None
    cidr: str | None = None
    priority: Annotated[int, Field(ge=-1000, le=1000)] = 500

    @model_validator(mode="after")
    def _validate_rule(self) -> Self:
        """
        Validate protocol-specific port ranges and optional CIDR filter.

        :raises ValueError: if ports are attached to non-L4 protocols or inverted.
        """
        if (self.port_start is not None or self.port_end is not None) and self.protocol not in ("tcp", "udp"):
            raise ValueError("port filters apply only to tcp or udp protocol")
        if self.port_start is not None and self.port_end is not None and self.port_start > self.port_end:
            raise ValueError("port_start cannot exceed port_end")
        if self.cidr is not None:
            IPv4Network(self.cidr, strict=False)
        return self


class SecurityGroupSpec(_NetMessage):
    """
    Named libvirt network filter compiled from typed rules.
    """

    name: NET_NAME
    rules: Annotated[list[SecurityRuleSpec], Field(min_length=1, max_length=64)]


class HostBondCreateSpec(_NetMessage):
    """
    Specification for defining or updating a Linux link bond interface via libvirt.
    """

    name: IFACE_NAME
    mode: BondMode = "802.3ad"
    members: Annotated[list[IFACE_NAME], Field(min_length=2, max_length=16)]
    mtu: Annotated[int, Field(ge=576, le=9000)] | None = None
    miimon_ms: Annotated[int, Field(ge=10, le=10000)] = 100
    ipv4_cidr: str | None = None

    @model_validator(mode="after")
    def _validate_bond(self) -> Self:
        """
        Require distinct member interfaces and valid optional IPv4 interface CIDR.

        :raises ValueError: if member names duplicate, match the bond name, or CIDR is invalid.
        """
        if len(set(self.members)) != len(self.members):
            raise ValueError("bond members must be unique")
        if self.name in self.members:
            raise ValueError("bond name cannot appear in its own members list")
        if self.ipv4_cidr is not None:
            IPv4Interface(self.ipv4_cidr)
        return self


class HostBondResult(_NetMessage):
    """
    Reported libvirt host bond interface state after agent apply.
    """

    name: str
    mode: str
    members: list[str]
    active: bool


class FloatingIpSyncSpec(_NetMessage):
    """
    Floating IP host filter synchronization payload pushed when binding or releasing.
    """

    allocation_id: UUID
    floating_ip: str
    action: Literal["bind", "unbind"]
    target_ip: str | None = None
    mac: str | None = None
