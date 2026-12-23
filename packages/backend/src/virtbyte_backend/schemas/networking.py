"""
Request and response schemas for host virtual networks, IPAM allocations, floating IPs and security groups.
"""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.models import HostBond, IpAllocation, SecurityGroup, VirtualNetwork
from virtbyte_backend.schemas.common import unix_ms
from virtbyte_contracts.networking import BondMode, NetworkForwardMode, SecurityRuleSpec

__all__ = [
    "FloatingIpBindRequest",
    "HostBondCreate",
    "HostBondView",
    "IpAllocationCreate",
    "IpAllocationView",
    "ProjectIpAllocationRequest",
    "SecurityGroupCreate",
    "SecurityGroupView",
    "VirtualNetworkCreate",
    "VirtualNetworkView",
]


class ProjectIpAllocationRequest(BaseModel):
    """
    Reserve an explicit or auto-assigned IPv4 address or floating IP within a project.
    """

    model_config = ConfigDict(extra="forbid")

    virtual_network_id: UUID
    vm_id: UUID | None = None
    requested_ip: str | None = None
    mac: str | None = None
    is_floating: bool = False


class VirtualNetworkCreate(BaseModel):
    """
    Create or apply a virtual network / bridge / VLAN on a host node.
    """

    model_config = ConfigDict(extra="forbid")

    node_id: UUID
    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    forward_mode: NetworkForwardMode = "isolated"
    bridge_name: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,14}$")
    vlan_id: int | None = Field(default=None, ge=1, le=4094)
    cidr: str | None = None
    gateway_ip: str | None = None
    dhcp_start: str | None = None
    dhcp_end: str | None = None
    autostart: bool = True


class VirtualNetworkView(BaseModel):
    """
    Control-plane virtual network summary.
    """

    id: UUID
    cluster_id: UUID
    node_id: UUID
    libvirt_uuid: UUID | None
    name: str
    forward_mode: str
    bridge_name: str | None
    vlan_id: int | None
    cidr: str | None
    gateway_ip: str | None
    dhcp_start: str | None
    dhcp_end: str | None
    state: str
    error: str | None
    created_at_unix_ms: int

    @classmethod
    def of(cls, network: VirtualNetwork) -> VirtualNetworkView:
        """
        Build API view of a ``VirtualNetwork`` row.

        :param network: virtual network ORM model.
        :return: API view of a ``VirtualNetwork`` row.
        """
        return cls(
            id=network.id,
            cluster_id=network.cluster_id,
            node_id=network.node_id,
            libvirt_uuid=network.libvirt_uuid,
            name=network.name,
            forward_mode=network.forward_mode,
            bridge_name=network.bridge_name,
            vlan_id=network.vlan_id,
            cidr=network.cidr,
            gateway_ip=network.gateway_ip,
            dhcp_start=network.dhcp_start,
            dhcp_end=network.dhcp_end,
            state=network.state,
            error=network.error,
            created_at_unix_ms=unix_ms(network.created_at),
        )


class IpAllocationCreate(BaseModel):
    """
    Reserve an explicit or auto-allocated IPv4 IPAM address or floating IP.
    """

    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    vm_id: UUID | None = None
    requested_ip: str | None = None
    mac: str | None = Field(default=None, pattern=r"^52:54:00(:[0-9a-f]{2}){3}$")
    is_floating: bool = False


class FloatingIpBindRequest(BaseModel):
    """
    Attach or detach a floating IP allocation to/from a target VM.
    """

    model_config = ConfigDict(extra="forbid")

    vm_id: UUID | None = None


class IpAllocationView(BaseModel):
    """
    An allocated IPv4 IPAM lease or floating IP.
    """

    id: UUID
    virtual_network_id: UUID
    project_id: UUID
    vm_id: UUID | None
    ip_address: str
    mac: str | None
    is_floating: bool
    bound_vm_id: UUID | None
    created_at_unix_ms: int
    owner_user_id: UUID | None = None
    owner_display_name: str | None = None

    @classmethod
    def of(cls, allocation: IpAllocation, *, owner_display_name: str | None = None) -> IpAllocationView:
        """
        Build API view of an ``IpAllocation`` row.

        :param allocation: allocation ORM model.
        :param owner_display_name: optional resolved owner display name.
        :return: API view of an ``IpAllocation`` row.
        """
        return cls(
            id=allocation.id,
            virtual_network_id=allocation.virtual_network_id,
            project_id=allocation.project_id,
            vm_id=allocation.vm_id,
            ip_address=allocation.ip_address,
            mac=allocation.mac,
            is_floating=allocation.is_floating,
            bound_vm_id=allocation.bound_vm_id,
            created_at_unix_ms=unix_ms(allocation.created_at),
            owner_user_id=allocation.owner_user_id,
            owner_display_name=owner_display_name,
        )


class SecurityGroupCreate(BaseModel):
    """
    Define a project security group with directional firewall rules.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    description: str | None = Field(default=None, max_length=256)
    rules: list[SecurityRuleSpec] = Field(min_length=1, max_length=64)


class SecurityGroupView(BaseModel):
    """
    Project security group and compiled rules.
    """

    id: UUID
    project_id: UUID
    name: str
    description: str | None
    rules: list[SecurityRuleSpec]
    created_at_unix_ms: int
    owner_user_id: UUID | None = None
    owner_display_name: str | None = None

    @classmethod
    def of(cls, group: SecurityGroup, *, owner_display_name: str | None = None) -> SecurityGroupView:
        """
        Build API view of a ``SecurityGroup`` row.

        :param group: security group ORM model.
        :param owner_display_name: optional resolved owner display name.
        :return: API view of a ``SecurityGroup`` row.
        """
        return cls(
            id=group.id,
            project_id=group.project_id,
            name=group.name,
            description=group.description,
            rules=[SecurityRuleSpec.model_validate(rule) for rule in (group.rules or [])],
            created_at_unix_ms=unix_ms(group.created_at),
            owner_user_id=group.owner_user_id,
            owner_display_name=owner_display_name,
        )


class HostBondCreate(BaseModel):
    """
    Create and activate a Linux link aggregation bond interface on a host node.
    """

    model_config = ConfigDict(extra="forbid")

    node_id: UUID
    name: str = Field(min_length=1, max_length=15, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,14}$")
    mode: BondMode = "802.3ad"
    members: list[str] = Field(min_length=2, max_length=16)
    mtu: int | None = Field(default=None, ge=576, le=9000)
    miimon_ms: int = Field(default=100, ge=10, le=10000)
    ipv4_cidr: str | None = None


class HostBondView(BaseModel):
    """
    Control-plane view of a managed host link bond.
    """

    id: UUID
    cluster_id: UUID
    node_id: UUID
    name: str
    mode: str
    members: list[str]
    mtu: int | None
    miimon_ms: int
    ipv4_cidr: str | None
    state: str
    error: str | None
    created_at_unix_ms: int

    @classmethod
    def of(cls, bond: HostBond) -> HostBondView:
        """
        Build API view from a ``HostBond`` ORM row.

        :param bond: host bond ORM model.
        :return: API view from a ``HostBond`` ORM row.
        """
        return cls(
            id=bond.id,
            cluster_id=bond.cluster_id,
            node_id=bond.node_id,
            name=bond.name,
            mode=bond.mode,
            members=list(bond.members or []),
            mtu=bond.mtu,
            miimon_ms=bond.miimon_ms,
            ipv4_cidr=bond.ipv4_cidr,
            state=bond.state,
            error=bond.error,
            created_at_unix_ms=unix_ms(bond.created_at),
        )
