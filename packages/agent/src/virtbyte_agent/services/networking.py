"""
Manage host virtual networks (NAT, isolated, bridged, VLAN) and libvirt nwfilter security groups.
"""

import contextlib
from ipaddress import IPv4Interface, IPv4Network
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.rpc.errors import (
    NoFilterError,
    NoInterfaceError,
    NoNetworkError,
    NotSupportedError,
    OperationInvalidError,
)
from libvirtpy.xml._shared.network import Bandwidth, Inbound, Outbound, VirtualPort, Vlan, VlanTag
from libvirtpy.xml.interface import HostInterface, HostInterfaceBond, InterfaceProtocol
from libvirtpy.xml.interface.interface import BondMiimon, InterfaceMtu, InterfaceStart, ProtocolIp
from libvirtpy.xml.network import (
    DhcpRange,
    Network,
    NetworkBridge,
    NetworkDhcp,
    NetworkForward,
    NetworkIp,
    NetworkMtu,
    Portgroup,
)
from libvirtpy.xml.nwfilter import Filter, FilterRule
from libvirtpy.xml.nwfilter.rules import AllRule, IcmpRule, TcpRule, UdpRule

from virtbyte_contracts.networking import (
    FloatingIpSyncSpec,
    HostBondCreateSpec,
    HostBondResult,
    HostNetworkResult,
    SecurityGroupSpec,
    SecurityRuleSpec,
    VdsPortGroupSpec,
    VirtualNetworkCreateSpec,
)

__all__ = ["HostNetworkService", "build_bond_model", "build_network_model", "build_nwfilter_model"]


class HostNetworkService:
    """
    Applies typed virtual network and packet-filter definitions to libvirt.
    """

    def __init__(self, client: AsyncLibvirtClient) -> None:
        """
        Create the network manager.

        :param client: connected libvirt client with write access.
        """
        self._client = client

    async def apply_network(self, spec: VirtualNetworkCreateSpec) -> HostNetworkResult:
        """
        Define (or redefine) a persistent libvirt network and ensure it is active.

        :param spec: validated virtual network specification.
        """
        model = build_network_model(spec)
        defined = await self._client.define_network(model)
        if spec.autostart:
            await self._client.set_network_autostart(defined.name, True)

        if not await _is_active_safe(self._client, defined.name):
            await self._client.start_network(defined.name)

        return HostNetworkResult(
            network_uuid=UUID(str(defined.uuid)),
            name=defined.name,
            bridge=defined.bridge.name if defined.bridge else None,
            forward_mode=defined.forward.mode if defined.forward else "isolated",
            active=True,
        )

    async def remove_network(self, network_uuid: UUID) -> None:
        """
        Stop (if running) and undefine a libvirt virtual network idempotently.

        :param network_uuid: libvirt network UUID to remove.
        """
        try:
            net = await self._client.lookup_network(network_uuid)
        except NoNetworkError:
            return

        if await _is_active_safe(self._client, net.name):
            with contextlib.suppress(OperationInvalidError):
                await self._client.destroy_network(network_uuid)
        with contextlib.suppress(NoNetworkError):
            await self._client.undefine_network(network_uuid)

    async def apply_security_group(self, spec: SecurityGroupSpec) -> str:
        """
        Define or replace a libvirt network filter representing ``spec``.

        :param spec: typed security group rules.
        :return: defined libvirt filter name.
        """
        filt = await self._client.define_nwfilter(build_nwfilter_model(spec))
        return filt.name

    async def remove_security_group(self, name: str) -> None:
        """
        Remove a libvirt network filter by name if it exists.

        :param name: filter name.
        """
        with contextlib.suppress(NoFilterError):
            await self._client.undefine_nwfilter(name)

    async def apply_bond(self, spec: HostBondCreateSpec) -> HostBondResult:
        """
        Define (or update) a persistent Linux link bond interface via libvirt and start it.

        :param spec: validated bond mode, slave interfaces and addressing.
        """
        defined = await self._client.define_host_interface(build_bond_model(spec))
        if not await _is_bond_active(self._client, defined.name or spec.name):
            with contextlib.suppress(OperationInvalidError):
                await self._client.start_host_interface(defined.name or spec.name)

        return HostBondResult(
            name=defined.name or spec.name,
            mode=spec.mode,
            members=list(spec.members),
            active=True,
        )

    async def remove_bond(self, name: str) -> None:
        """
        Stop (if active) and undefine a libvirt host bond interface idempotently.

        :param name: bond interface name.
        """
        try:
            iface = await self._client.lookup_host_interface(name)
        except NoInterfaceError:
            return

        if await _is_bond_active(self._client, iface.name or name):
            with contextlib.suppress(OperationInvalidError):
                await self._client.destroy_host_interface(name)
        with contextlib.suppress(NoInterfaceError):
            await self._client.undefine_host_interface(name)

    async def sync_floating_ip(self, spec: FloatingIpSyncSpec) -> str:
        """
        Bind or remove a floating IP host nwfilter entry for a project VM allocation.

        :param spec: floating IP address, target VM IP/MAC and bind/unbind action.
        :return: host filter name.
        """
        filter_name = f"virtbyte-fip-{spec.allocation_id}"
        if spec.action == "unbind":
            await self.remove_security_group(filter_name)
            return filter_name

        rules = [
            SecurityRuleSpec(
                direction="in", action="accept", protocol="all", cidr=f"{spec.floating_ip}/32", priority=200
            ),
            SecurityRuleSpec(
                direction="out",
                action="accept",
                protocol="all",
                cidr=f"{spec.target_ip}/32" if spec.target_ip else None,
                priority=200,
            ),
        ]
        filt = await self._client.define_nwfilter(
            build_nwfilter_model(SecurityGroupSpec(name=filter_name, rules=rules))
        )
        return filt.name


def build_network_model(spec: VirtualNetworkCreateSpec) -> Network:
    """
    Construct a typed ``libvirtpy.xml.network.Network`` model from ``spec``.

    :param spec: virtual network specification.
    """
    is_ovs = spec.virtualport_type == "openvswitch"
    bridge = None
    if spec.bridge_name:
        stp = None if is_ovs else True
        delay = None if is_ovs else 0
        bridge = NetworkBridge(name=spec.bridge_name, stp=stp, delay=delay)

    forward = None if spec.forward_mode == "isolated" else NetworkForward(mode=spec.forward_mode)
    vlan = Vlan(tags=[VlanTag(id=spec.vlan_id)]) if spec.vlan_id is not None else None
    mtu = NetworkMtu(size=spec.mtu) if spec.mtu is not None else None

    virtualport = VirtualPort(type=spec.virtualport_type) if spec.virtualport_type else None
    portgroups = [_build_portgroup_model(pg, virtualport=virtualport) for pg in spec.portgroups]

    ips: list[NetworkIp] = []
    if spec.cidr is not None:
        net = IPv4Network(spec.cidr, strict=False)
        gw = spec.gateway_ip or str(next(net.hosts()))
        dhcp = None
        if spec.dhcp_start is not None and spec.dhcp_end is not None:
            dhcp = NetworkDhcp(ranges=[DhcpRange(start=spec.dhcp_start, end=spec.dhcp_end)])

        ips.append(NetworkIp(address=gw, prefix=net.prefixlen, dhcp=dhcp))

    return Network(
        name=spec.name,
        bridge=bridge,
        mtu=mtu,
        forward=forward,
        virtualport=virtualport,
        trust_guest_rx_filters=spec.trust_guest_rx_filters,
        portgroups=portgroups,
        vlan=vlan,
        ips=ips,
    )


def build_nwfilter_model(spec: SecurityGroupSpec) -> Filter:
    """
    Compile typed rules into a libvirt ``Filter`` XML model.

    :param spec: security group rules.
    """
    rules = [_compile_rule(rule) for rule in spec.rules]
    return Filter(name=spec.name, chain="root", rules=rules)


def build_bond_model(spec: HostBondCreateSpec) -> HostInterface:
    """
    Construct a typed ``libvirtpy.xml.interface.HostInterface`` bond definition from ``spec``.

    :param spec: validated host bond interface specification.
    """
    mtu = InterfaceMtu(size=spec.mtu) if spec.mtu is not None else None
    protocols: list[InterfaceProtocol] = []
    if spec.ipv4_cidr is not None:
        addr = IPv4Interface(spec.ipv4_cidr)
        protocols.append(
            InterfaceProtocol(family="ipv4", ips=[ProtocolIp(address=str(addr.ip), prefix=addr.network.prefixlen)])
        )

    bond = HostInterfaceBond(
        mode=spec.mode,
        miimon=BondMiimon(freq=spec.miimon_ms),
        interfaces=[HostInterface(type="ethernet", name=member) for member in spec.members],
    )
    return HostInterface(
        type="bond",
        name=spec.name,
        start=InterfaceStart(mode="onboot"),
        mtu=mtu,
        protocols=protocols,
        bond=bond,
    )


def _build_portgroup_model(pg: VdsPortGroupSpec, *, virtualport: VirtualPort | None) -> Portgroup:
    """
    Translate one ``VdsPortGroupSpec`` into a typed libvirt ``Portgroup`` element.

    :param pg: distributed switch port group specification.
    :param virtualport: optional virtualport inherited from the parent vDS.
    """
    vlan: Vlan | None = None
    if pg.trunk_vlan_ids:
        tags = [
            VlanTag(id=vid, native_mode="untagged" if vid == pg.native_vlan_id else None) for vid in pg.trunk_vlan_ids
        ]
        vlan = Vlan(trunk="yes", tags=tags)
    elif pg.vlan_id is not None:
        vlan = Vlan(tags=[VlanTag(id=pg.vlan_id)])

    has_in = any(v is not None for v in (pg.inbound_average_kbps, pg.inbound_peak_kbps, pg.inbound_burst_kib))
    has_out = any(v is not None for v in (pg.outbound_average_kbps, pg.outbound_peak_kbps, pg.outbound_burst_kib))
    inbound = None
    if has_in:
        inbound = Inbound(average=pg.inbound_average_kbps, peak=pg.inbound_peak_kbps, burst=pg.inbound_burst_kib)

    outbound = None
    if has_out:
        outbound = Outbound(average=pg.outbound_average_kbps, peak=pg.outbound_peak_kbps, burst=pg.outbound_burst_kib)

    bandwidth = Bandwidth(inbound=inbound, outbound=outbound) if (has_in or has_out) else None

    return Portgroup(
        name=pg.name,
        default=True if pg.default else None,
        trust_guest_rx_filters=pg.trust_guest_rx_filters,
        virtualport=virtualport,
        bandwidth=bandwidth,
        vlan=vlan,
    )


def _compile_rule(rule: SecurityRuleSpec) -> FilterRule:
    """
    Translate one typed rule into its corresponding ``libvirtpy`` rule element.

    :param rule: direction, action, protocol, ports and CIDR.
    """
    src_ip, src_mask = _split_cidr(rule.cidr)
    start = str(rule.port_start) if rule.port_start is not None else None
    end = str(rule.port_end) if rule.port_end is not None else start

    if rule.protocol == "tcp":
        return FilterRule(
            action=rule.action,
            direction=rule.direction,
            priority=rule.priority,
            tcp=TcpRule(srcipaddr=src_ip, srcipmask=src_mask, dstportstart=start, dstportend=end),
        )
    if rule.protocol == "udp":
        return FilterRule(
            action=rule.action,
            direction=rule.direction,
            priority=rule.priority,
            udp=UdpRule(srcipaddr=src_ip, srcipmask=src_mask, dstportstart=start, dstportend=end),
        )
    if rule.protocol == "icmp":
        return FilterRule(
            action=rule.action,
            direction=rule.direction,
            priority=rule.priority,
            icmp=IcmpRule(srcipaddr=src_ip, srcipmask=src_mask),
        )
    return FilterRule(
        action=rule.action,
        direction=rule.direction,
        priority=rule.priority,
        all=AllRule(srcipaddr=src_ip, srcipmask=src_mask),
    )


def _split_cidr(cidr: str | None) -> tuple[str | None, str | None]:
    """
    Split an IPv4 CIDR string into network address and netmask strings.

    :param cidr: CIDR string or ``None``.
    """
    if cidr is None:
        return None, None
    net = IPv4Network(cidr, strict=False)
    return str(net.network_address), str(net.netmask)


async def _is_active_safe(client: AsyncLibvirtClient, name: str) -> bool:
    """
    Return whether ``name`` is currently listed among active libvirt networks.

    :param client: libvirt connection.
    :param name: network name.
    :return: Whether ``name`` is currently listed among active libvirt networks.
    """
    active = await client.list_networks(active=True)
    return any(net.name == name for net in active)


async def _is_bond_active(client: AsyncLibvirtClient, name: str) -> bool:
    """
    Return whether a host bond interface is currently listed active.

    :param client: libvirt connection.
    :param name: host interface name.
    :return: Whether a host bond interface is currently listed active.
    """
    try:
        return await client.is_host_interface_active(name)
    except NoInterfaceError, NotSupportedError:
        active = await client.list_host_interfaces(active=True)
        return any(iface.name == name for iface in active)
