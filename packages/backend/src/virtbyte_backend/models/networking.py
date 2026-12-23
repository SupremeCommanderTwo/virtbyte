"""
ORM models for host virtual networks, IPAM allocations, floating IPs, and security groups.
"""

import uuid
from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from virtbyte_backend.models.base import Base

__all__ = ["HostBond", "IpAllocation", "SecurityGroup", "VirtualNetwork"]


class VirtualNetwork(Base):
    """
    A control-plane-managed libvirt virtual network / bridge / VLAN on a node.
    """

    __tablename__ = "virtual_networks"
    __table_args__ = (
        UniqueConstraint("node_id", "name", name="uq_virtual_networks_node_name"),
        CheckConstraint("forward_mode IN ('nat', 'isolated', 'bridge', 'route', 'open')", name="forward_mode_known"),
        CheckConstraint("vlan_id IS NULL OR vlan_id BETWEEN 1 AND 4094", name="vlan_range"),
        CheckConstraint("state IN ('ACTIVE', 'INACTIVE', 'FAILED')", name="state_known"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id"))
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    libvirt_uuid: Mapped[UUID | None] = mapped_column(default=None)
    name: Mapped[str] = mapped_column(String)
    forward_mode: Mapped[str] = mapped_column(String, default="isolated")
    bridge_name: Mapped[str | None] = mapped_column(String, default=None)
    vlan_id: Mapped[int | None] = mapped_column(Integer, default=None)
    cidr: Mapped[str | None] = mapped_column(String, default=None)
    gateway_ip: Mapped[str | None] = mapped_column(String, default=None)
    dhcp_start: Mapped[str | None] = mapped_column(String, default=None)
    dhcp_end: Mapped[str | None] = mapped_column(String, default=None)
    state: Mapped[str] = mapped_column(String, default="ACTIVE")
    error: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class IpAllocation(Base):
    """
    Reserved IPv4 IPAM lease or floating IP assignable to project VMs.
    """

    __tablename__ = "ip_allocations"
    __table_args__ = (
        UniqueConstraint("virtual_network_id", "ip_address", name="uq_ip_allocations_network_ip"),
        Index("ix_ip_allocations_project", "project_id", "id"),
        Index("ix_ip_allocations_owner", "project_id", "owner_user_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    virtual_network_id: Mapped[UUID] = mapped_column(ForeignKey("virtual_networks.id", ondelete="CASCADE"))
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    owner_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identity_users.id", ondelete="SET NULL"), default=None
    )
    vm_id: Mapped[UUID | None] = mapped_column(default=None)
    ip_address: Mapped[str] = mapped_column(String)
    mac: Mapped[str | None] = mapped_column(String, default=None)
    is_floating: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    bound_vm_id: Mapped[UUID | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class SecurityGroup(Base):
    """
    A project-owned set of directional firewall rules compiled into host nwfilters.
    """

    __tablename__ = "security_groups"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_security_groups_project_name"),
        Index("ix_security_groups_owner", "project_id", "owner_user_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    owner_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identity_users.id", ondelete="SET NULL"), default=None
    )
    name: Mapped[str] = mapped_column(String)
    description: Mapped[str | None] = mapped_column(String, default=None)
    rules: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class HostBond(Base):
    """
    A control-plane-managed Linux link aggregation bond interface on a node.
    """

    __tablename__ = "host_bonds"
    __table_args__ = (
        UniqueConstraint("node_id", "name", name="uq_host_bonds_node_name"),
        CheckConstraint(
            "mode IN ('balance-rr', 'active-backup', 'balance-xor', 'broadcast',"
            " '802.3ad', 'balance-tlb', 'balance-alb')",
            name="mode_known",
        ),
        CheckConstraint("state IN ('ACTIVE', 'INACTIVE', 'FAILED')", name="state_known"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id"))
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id"))
    name: Mapped[str] = mapped_column(String)
    mode: Mapped[str] = mapped_column(String, default="802.3ad")
    members: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    mtu: Mapped[int | None] = mapped_column(Integer, default=None)
    miimon_ms: Mapped[int] = mapped_column(Integer, default=100)
    ipv4_cidr: Mapped[str | None] = mapped_column(String, default=None)
    state: Mapped[str] = mapped_column(String, default="ACTIVE")
    error: Mapped[str | None] = mapped_column(String, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
