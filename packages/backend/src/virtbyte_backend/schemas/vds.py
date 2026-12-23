"""
Pydantic v2 API schemas for cluster Distributed Virtual Switches (vDS), Port Groups, and host reconciliation.
"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from virtbyte_backend.models import DistributedPortGroup, DistributedSwitch, DistributedSwitchHostState, Node

__all__ = [
    "DistributedPortGroupCreate",
    "DistributedPortGroupUpdate",
    "DistributedPortGroupView",
    "DistributedSwitchCreate",
    "DistributedSwitchHostStateView",
    "DistributedSwitchReconcileResult",
    "DistributedSwitchUpdate",
    "DistributedSwitchView",
    "VdsSwitchType",
    "VdsVlanMode",
]

type VdsSwitchType = Literal["bridge", "openvswitch", "isolated", "nat"]
type VdsVlanMode = Literal["none", "access", "trunk"]
type NetName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
type IfaceName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,14}$")]


class _Strict(BaseModel):
    """
    Base API payload rejecting unknown fields.
    """

    model_config = ConfigDict(extra="forbid")


class DistributedPortGroupCreate(_Strict):
    """
    Create payload for a vDS Port Group carrying VLAN, trunk, QoS, and RX-filter settings.
    """

    name: NetName
    is_default: bool = False
    vlan_mode: VdsVlanMode = "none"
    vlan_id: int | None = Field(default=None, ge=1, le=4094)
    trunk_vlans: list[Annotated[int, Field(ge=1, le=4094)]] = Field(default_factory=list, max_length=128)
    native_vlan_id: int | None = Field(default=None, ge=1, le=4094)
    ingress_avg_kbps: int | None = Field(default=None, ge=0, le=100_000_000)
    ingress_peak_kbps: int | None = Field(default=None, ge=0, le=100_000_000)
    ingress_burst_kib: int | None = Field(default=None, ge=0, le=1_048_576)
    egress_avg_kbps: int | None = Field(default=None, ge=0, le=100_000_000)
    egress_peak_kbps: int | None = Field(default=None, ge=0, le=100_000_000)
    egress_burst_kib: int | None = Field(default=None, ge=0, le=1_048_576)
    trust_guest_rx_filters: bool | None = None


class DistributedPortGroupUpdate(_Strict):
    """
    Partial update payload for a vDS Port Group.
    """

    is_default: bool | None = None
    vlan_mode: VdsVlanMode | None = None
    vlan_id: int | None = Field(default=None, ge=1, le=4094)
    trunk_vlans: list[Annotated[int, Field(ge=1, le=4094)]] | None = Field(default=None, max_length=128)
    native_vlan_id: int | None = Field(default=None, ge=1, le=4094)
    clear_vlan: bool = False
    ingress_avg_kbps: int | None = Field(default=None, ge=0, le=100_000_000)
    ingress_peak_kbps: int | None = Field(default=None, ge=0, le=100_000_000)
    ingress_burst_kib: int | None = Field(default=None, ge=0, le=1_048_576)
    egress_avg_kbps: int | None = Field(default=None, ge=0, le=100_000_000)
    egress_peak_kbps: int | None = Field(default=None, ge=0, le=100_000_000)
    egress_burst_kib: int | None = Field(default=None, ge=0, le=1_048_576)
    clear_qos: bool = False
    trust_guest_rx_filters: bool | None = None


class DistributedSwitchCreate(_Strict):
    """
    Create payload defining a cluster-wide Distributed Virtual Switch.
    """

    cluster_id: UUID
    name: NetName
    description: str | None = Field(default=None, max_length=256)
    switch_type: VdsSwitchType = "bridge"
    bridge_name: IfaceName
    uplink_bond: IfaceName | None = None
    mtu: int = Field(default=1500, ge=576, le=9216)
    promiscuous_mode: bool = False
    forged_transmits: bool = False
    mac_changes: bool = False
    reconcile_immediately: bool = True
    portgroups: list[DistributedPortGroupCreate] = Field(default_factory=list, max_length=64)


class DistributedSwitchUpdate(_Strict):
    """
    Update payload modifying MTU, uplink, security policy, or description of a vDS.
    """

    description: str | None = Field(default=None, max_length=256)
    bridge_name: IfaceName | None = None
    uplink_bond: IfaceName | None = None
    mtu: int | None = Field(default=None, ge=576, le=9216)
    promiscuous_mode: bool | None = None
    forged_transmits: bool | None = None
    mac_changes: bool | None = None


class DistributedPortGroupView(BaseModel):
    """
    Serialized view of a vDS Port Group.
    """

    id: UUID
    switch_id: UUID
    name: str
    is_default: bool
    vlan_mode: str
    vlan_id: int | None
    trunk_vlans: list[int]
    native_vlan_id: int | None
    ingress_avg_kbps: int | None
    ingress_peak_kbps: int | None
    ingress_burst_kib: int | None
    egress_avg_kbps: int | None
    egress_peak_kbps: int | None
    egress_burst_kib: int | None
    trust_guest_rx_filters: bool | None
    created_at: datetime

    @classmethod
    def of(cls, pg: DistributedPortGroup) -> DistributedPortGroupView:
        """
        Build ``DistributedPortGroupView`` from ORM row.

        :param pg: ORM port group row.
        :return: ``DistributedPortGroupView`` from ORM row.
        """
        return cls(
            id=pg.id,
            switch_id=pg.switch_id,
            name=pg.name,
            is_default=pg.is_default,
            vlan_mode=pg.vlan_mode,
            vlan_id=pg.vlan_id,
            trunk_vlans=list(pg.trunk_vlans or []),
            native_vlan_id=pg.native_vlan_id,
            ingress_avg_kbps=pg.ingress_avg_kbps,
            ingress_peak_kbps=pg.ingress_peak_kbps,
            ingress_burst_kib=pg.ingress_burst_kib,
            egress_avg_kbps=pg.egress_avg_kbps,
            egress_peak_kbps=pg.egress_peak_kbps,
            egress_burst_kib=pg.egress_burst_kib,
            trust_guest_rx_filters=pg.trust_guest_rx_filters,
            created_at=pg.created_at,
        )


class DistributedSwitchHostStateView(BaseModel):
    """
    Per-host reconciliation state view of a vDS on a cluster member node.
    """

    node_id: UUID
    node_name: str
    node_status: str
    libvirt_network_uuid: UUID | None
    reconciled_version: int
    in_sync: bool
    status: str
    last_error: str | None
    last_synced_at: datetime | None

    @classmethod
    def build(
        cls,
        *,
        node: Node,
        node_status: str,
        switch_version: int,
        state: DistributedSwitchHostState | None,
    ) -> DistributedSwitchHostStateView:
        """
        Merge cluster node connectivity status with stored vDS reconciliation state.

        :param node: cluster node.
        :param node_status: connectivity state string.
        :param switch_version: current desired switch revision.
        :param state: optional stored host sync record.
        """
        if state is None:
            return cls(
                node_id=node.id,
                node_name=node.name,
                node_status=node_status,
                libvirt_network_uuid=None,
                reconciled_version=0,
                in_sync=False,
                status="PENDING",
                last_error=None,
                last_synced_at=None,
            )

        in_sync = state.status == "SYNCED" and state.reconciled_version == switch_version
        return cls(
            node_id=node.id,
            node_name=node.name,
            node_status=node_status,
            libvirt_network_uuid=state.libvirt_network_uuid,
            reconciled_version=state.reconciled_version,
            in_sync=in_sync,
            status=state.status,
            last_error=state.last_error,
            last_synced_at=state.last_synced_at,
        )


class DistributedSwitchView(BaseModel):
    """
    Full view of a cluster Distributed Virtual Switch, its port groups, and per-node sync status.
    """

    id: UUID
    cluster_id: UUID
    name: str
    description: str | None
    switch_type: str
    bridge_name: str
    uplink_bond: str | None
    mtu: int
    promiscuous_mode: bool
    forged_transmits: bool
    mac_changes: bool
    version: int
    portgroups: list[DistributedPortGroupView]
    host_states: list[DistributedSwitchHostStateView]
    created_at: datetime

    @classmethod
    def of(
        cls,
        switch: DistributedSwitch,
        *,
        portgroups: list[DistributedPortGroupView],
        host_states: list[DistributedSwitchHostStateView],
    ) -> DistributedSwitchView:
        """
        Build ``DistributedSwitchView`` from ORM switch and hydrated children.

        :param switch: ORM distributed switch row.
        :param portgroups: child port group views.
        :param host_states: per-host reconciliation views.
        :return: ``DistributedSwitchView`` from ORM switch and hydrated children.
        """
        return cls(
            id=switch.id,
            cluster_id=switch.cluster_id,
            name=switch.name,
            description=switch.description,
            switch_type=switch.switch_type,
            bridge_name=switch.bridge_name,
            uplink_bond=switch.uplink_bond,
            mtu=switch.mtu,
            promiscuous_mode=switch.promiscuous_mode,
            forged_transmits=switch.forged_transmits,
            mac_changes=switch.mac_changes,
            version=switch.version,
            portgroups=portgroups,
            host_states=host_states,
            created_at=switch.created_at,
        )


class DistributedSwitchReconcileResult(BaseModel):
    """
    Summary of pushing a Distributed Virtual Switch across all cluster nodes.
    """

    switch_id: UUID
    switch_version: int
    synced_count: int
    failed_count: int
    host_states: list[DistributedSwitchHostStateView]
