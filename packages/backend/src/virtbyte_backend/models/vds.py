"""
ORM models for cluster-wide Distributed Virtual Switches (vDS), Port Groups, and host reconciliation states.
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

__all__ = ["DistributedPortGroup", "DistributedSwitch", "DistributedSwitchHostState"]


class DistributedSwitch(Base):
    """
    Cluster-wide virtual switch definition reconciled across every active host in a cluster.
    """

    __tablename__ = "distributed_switches"
    __table_args__ = (
        UniqueConstraint("cluster_id", "name", name="uq_distributed_switches_cluster_name"),
        CheckConstraint("length(name) BETWEEN 1 AND 64", name="name_length"),
        CheckConstraint("switch_type IN ('bridge', 'openvswitch', 'isolated', 'nat')", name="switch_type_known"),
        CheckConstraint("mtu BETWEEN 576 AND 9216", name="mtu_range"),
        CheckConstraint("version >= 1", name="version_positive"),
        Index("ix_distributed_switches_cluster", "cluster_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    cluster_id: Mapped[UUID] = mapped_column(ForeignKey("clusters.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String)
    description: Mapped[str | None] = mapped_column(String, default=None)
    switch_type: Mapped[str] = mapped_column(String, default="bridge", server_default="bridge")
    bridge_name: Mapped[str] = mapped_column(String)
    uplink_bond: Mapped[str | None] = mapped_column(String, default=None)
    mtu: Mapped[int] = mapped_column(Integer, default=1500, server_default="1500")
    promiscuous_mode: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    forged_transmits: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    mac_changes: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class DistributedPortGroup(Base):
    """
    VLAN, trunking, QoS bandwidth shaping, and RX filter policy group inside a ``DistributedSwitch``.
    """

    __tablename__ = "distributed_port_groups"
    __table_args__ = (
        UniqueConstraint("switch_id", "name", name="uq_distributed_port_groups_switch_name"),
        CheckConstraint("length(name) BETWEEN 1 AND 64", name="name_length"),
        CheckConstraint("vlan_mode IN ('none', 'access', 'trunk')", name="vlan_mode_known"),
        CheckConstraint("vlan_id IS NULL OR vlan_id BETWEEN 1 AND 4094", name="vlan_range"),
        CheckConstraint("native_vlan_id IS NULL OR native_vlan_id BETWEEN 1 AND 4094", name="native_vlan_range"),
        Index("ix_distributed_port_groups_switch", "switch_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    switch_id: Mapped[UUID] = mapped_column(ForeignKey("distributed_switches.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    vlan_mode: Mapped[str] = mapped_column(String, default="none", server_default="none")
    vlan_id: Mapped[int | None] = mapped_column(Integer, default=None)
    trunk_vlans: Mapped[list[int]] = mapped_column(JSONB, default=list, server_default="[]")
    native_vlan_id: Mapped[int | None] = mapped_column(Integer, default=None)
    ingress_avg_kbps: Mapped[int | None] = mapped_column(Integer, default=None)
    ingress_peak_kbps: Mapped[int | None] = mapped_column(Integer, default=None)
    ingress_burst_kib: Mapped[int | None] = mapped_column(Integer, default=None)
    egress_avg_kbps: Mapped[int | None] = mapped_column(Integer, default=None)
    egress_peak_kbps: Mapped[int | None] = mapped_column(Integer, default=None)
    egress_burst_kib: Mapped[int | None] = mapped_column(Integer, default=None)
    trust_guest_rx_filters: Mapped[bool | None] = mapped_column(Boolean, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())

    @property
    def bandwidth_summary(self) -> dict[str, dict[str, int | None]]:
        """
        Return ingress and egress QoS settings as a plain mapping.

        :return: Ingress and egress QoS settings as a plain mapping.
        """
        return {
            "ingress": {
                "avg": self.ingress_avg_kbps,
                "peak": self.ingress_peak_kbps,
                "burst": self.ingress_burst_kib,
            },
            "egress": {
                "avg": self.egress_avg_kbps,
                "peak": self.egress_peak_kbps,
                "burst": self.egress_burst_kib,
            },
        }


class DistributedSwitchHostState(Base):
    """
    Per-host reconciliation state recording the latest vDS version applied on each cluster member.
    """

    __tablename__ = "distributed_switch_host_states"
    __table_args__ = (
        UniqueConstraint("switch_id", "node_id", name="uq_dvs_host_states_switch_node"),
        CheckConstraint("status IN ('PENDING', 'SYNCED', 'FAILED')", name="status_known"),
        Index("ix_dvs_host_states_switch", "switch_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    switch_id: Mapped[UUID] = mapped_column(ForeignKey("distributed_switches.id", ondelete="CASCADE"))
    node_id: Mapped[UUID] = mapped_column(ForeignKey("nodes.id", ondelete="CASCADE"))
    libvirt_network_uuid: Mapped[UUID | None] = mapped_column(default=None)
    reconciled_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[str] = mapped_column(String, default="PENDING", server_default="PENDING")
    last_error: Mapped[str | None] = mapped_column(String, default=None)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
