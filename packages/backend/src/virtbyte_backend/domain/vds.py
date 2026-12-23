"""
Pure domain validation and libvirt network spec compilation for cluster-wide Distributed Virtual Switches.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from virtbyte_contracts.networking import NetworkForwardMode, VdsPortGroupSpec, VirtualNetworkCreateSpec

__all__ = [
    "PortGroupSpecInput",
    "SwitchSecurity",
    "SwitchSpecInput",
    "compile_vds_network_spec",
    "validate_portgroup_input",
]


@dataclass(frozen=True, slots=True)
class PortGroupSpecInput:
    """
    Pure domain representation of a distributed switch port group configuration.
    """

    name: str
    is_default: bool
    vlan_mode: str
    vlan_id: int | None
    trunk_vlans: tuple[int, ...]
    native_vlan_id: int | None
    ingress_avg_kbps: int | None
    ingress_peak_kbps: int | None
    ingress_burst_kib: int | None
    egress_avg_kbps: int | None
    egress_peak_kbps: int | None
    egress_burst_kib: int | None
    trust_guest_rx_filters: bool | None


@dataclass(frozen=True, slots=True)
class SwitchSecurity:
    """
    Guest traffic trust configuration of a distributed switch.
    """

    promiscuous_mode: bool
    forged_transmits: bool
    mac_changes: bool


@dataclass(frozen=True, slots=True)
class SwitchSpecInput:
    """
    Logical distributed switch datapath and security configuration.
    """

    name: str
    switch_type: str
    bridge_name: str
    mtu: int
    security: SwitchSecurity


def validate_portgroup_input(pg: PortGroupSpecInput) -> None:
    """
    Verify VLAN access/trunk mode consistency and QoS ingress/egress bounds.

    :param pg: port group input fields.
    :raises ValueError: if VLAN mode, trunk tags, or bandwidth bounds conflict.
    """
    if pg.vlan_mode not in ("none", "access", "trunk"):
        raise ValueError("vlan_mode must be 'none', 'access', or 'trunk'")

    if pg.vlan_mode == "access":
        if pg.vlan_id is None or not 1 <= pg.vlan_id <= 4094:
            raise ValueError("access vlan_mode requires vlan_id between 1 and 4094")

        if pg.trunk_vlans or pg.native_vlan_id is not None:
            raise ValueError("access port groups cannot define trunk_vlans or native_vlan_id")

    elif pg.vlan_mode == "trunk":
        if not pg.trunk_vlans:
            raise ValueError("trunk vlan_mode requires at least one trunk VLAN ID")

        if any(not 1 <= vid <= 4094 for vid in pg.trunk_vlans):
            raise ValueError("every trunk VLAN ID must be between 1 and 4094")

        if pg.vlan_id is not None:
            raise ValueError("trunk port groups cannot set single access vlan_id")

        if pg.native_vlan_id is not None and pg.native_vlan_id not in pg.trunk_vlans:
            raise ValueError("native_vlan_id must belong to trunk_vlans")

    else:
        has_vlan_fields = pg.vlan_id is not None or bool(pg.trunk_vlans) or pg.native_vlan_id is not None
        if has_vlan_fields:
            raise ValueError("vlan_mode='none' cannot specify access or trunk VLAN IDs")

    bad_ingress = (
        pg.ingress_avg_kbps is not None
        and pg.ingress_peak_kbps is not None
        and pg.ingress_peak_kbps < pg.ingress_avg_kbps
    )
    if bad_ingress:
        raise ValueError("ingress_peak_kbps cannot be lower than ingress_avg_kbps")

    bad_egress = (
        pg.egress_avg_kbps is not None and pg.egress_peak_kbps is not None and pg.egress_peak_kbps < pg.egress_avg_kbps
    )
    if bad_egress:
        raise ValueError("egress_peak_kbps cannot be lower than egress_avg_kbps")


def compile_vds_network_spec(
    switch: SwitchSpecInput, portgroups: Sequence[PortGroupSpecInput]
) -> VirtualNetworkCreateSpec:
    """
    Compile a distributed switch and ordered port groups into an agent network request.

    :param switch: datapath, bridge, MTU and switch security.
    :param portgroups: ordered port groups attached to the switch.
    """
    forward_mode: NetworkForwardMode
    if switch.switch_type in ("bridge", "openvswitch"):
        forward_mode = "bridge"
    elif switch.switch_type == "nat":
        forward_mode = "nat"
    else:
        forward_mode = "isolated"

    virtualport_type: Literal["openvswitch"] | None = "openvswitch" if switch.switch_type == "openvswitch" else None
    default_rx_trust = bool(
        switch.security.promiscuous_mode or switch.security.forged_transmits or switch.security.mac_changes
    )

    compiled_pgs = [
        VdsPortGroupSpec(
            name=pg.name,
            default=pg.is_default,
            vlan_id=pg.vlan_id if pg.vlan_mode == "access" else None,
            trunk_vlan_ids=list(dict.fromkeys(pg.trunk_vlans)) if pg.vlan_mode == "trunk" else [],
            native_vlan_id=pg.native_vlan_id if pg.vlan_mode == "trunk" else None,
            inbound_average_kbps=pg.ingress_avg_kbps,
            inbound_peak_kbps=pg.ingress_peak_kbps,
            inbound_burst_kib=pg.ingress_burst_kib,
            outbound_average_kbps=pg.egress_avg_kbps,
            outbound_peak_kbps=pg.egress_peak_kbps,
            outbound_burst_kib=pg.egress_burst_kib,
            trust_guest_rx_filters=(
                pg.trust_guest_rx_filters if pg.trust_guest_rx_filters is not None else default_rx_trust
            ),
        )
        for pg in portgroups
    ]

    return VirtualNetworkCreateSpec(
        name=switch.name,
        forward_mode=forward_mode,
        bridge_name=switch.bridge_name if forward_mode in ("bridge", "nat", "isolated") else None,
        mtu=switch.mtu,
        virtualport_type=virtualport_type,
        trust_guest_rx_filters=default_rx_trust,
        portgroups=compiled_pgs,
        autostart=True,
    )
