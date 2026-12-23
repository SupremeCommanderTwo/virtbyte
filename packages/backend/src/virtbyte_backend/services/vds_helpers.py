"""
Mapping and validation helpers between vDS API schemas, ORM models, and pure domain inputs.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from virtbyte_backend.domain.freshness import FreshnessPolicy, NodeFreshness, status_of
from virtbyte_backend.domain.vds import (
    PortGroupSpecInput,
    SwitchSecurity,
    SwitchSpecInput,
    compile_vds_network_spec,
    validate_portgroup_input,
)
from virtbyte_backend.errors import InvalidRequestError
from virtbyte_backend.models import DistributedPortGroup, DistributedSwitch, DistributedSwitchHostState, Node
from virtbyte_backend.schemas.vds import (
    DistributedPortGroupCreate,
    DistributedPortGroupUpdate,
    DistributedPortGroupView,
    DistributedSwitchCreate,
    DistributedSwitchHostStateView,
    DistributedSwitchUpdate,
    DistributedSwitchView,
)
from virtbyte_contracts.networking import VirtualNetworkCreateSpec

__all__ = [
    "SwitchInventory",
    "apply_pg_update",
    "apply_switch_update",
    "build_switch_views",
    "compile_switch_spec",
    "node_status_label",
    "pg_input_from_model",
    "pg_model_from_create",
    "switch_model_from_create",
    "validate_pg_create",
]


def validate_pg_create(body: DistributedPortGroupCreate) -> None:
    """
    Validate creation payload using pure domain rules, raising ``InvalidRequestError`` on failure.

    :param body: port group create payload.
    """
    spec = PortGroupSpecInput(
        name=body.name,
        is_default=body.is_default,
        vlan_mode=body.vlan_mode,
        vlan_id=body.vlan_id,
        trunk_vlans=tuple(body.trunk_vlans),
        native_vlan_id=body.native_vlan_id,
        ingress_avg_kbps=body.ingress_avg_kbps,
        ingress_peak_kbps=body.ingress_peak_kbps,
        ingress_burst_kib=body.ingress_burst_kib,
        egress_avg_kbps=body.egress_avg_kbps,
        egress_peak_kbps=body.egress_peak_kbps,
        egress_burst_kib=body.egress_burst_kib,
        trust_guest_rx_filters=body.trust_guest_rx_filters,
    )
    try:
        validate_portgroup_input(spec)
    except ValueError as error:
        raise InvalidRequestError(str(error)) from error


def pg_model_from_create(
    switch_id: UUID, body: DistributedPortGroupCreate, *, force_default: bool
) -> DistributedPortGroup:
    """
    Build a ``DistributedPortGroup`` ORM instance from validated API input.

    :param switch_id: parent vDS UUID.
    :param body: port group create fields.
    :param force_default: resolved default-portgroup flag.
    :return: A ``DistributedPortGroup`` ORM instance from validated API input.
    """
    return DistributedPortGroup(
        switch_id=switch_id,
        name=body.name,
        is_default=force_default,
        vlan_mode=body.vlan_mode,
        vlan_id=body.vlan_id,
        trunk_vlans=list(dict.fromkeys(body.trunk_vlans)),
        native_vlan_id=body.native_vlan_id,
        ingress_avg_kbps=body.ingress_avg_kbps,
        ingress_peak_kbps=body.ingress_peak_kbps,
        ingress_burst_kib=body.ingress_burst_kib,
        egress_avg_kbps=body.egress_avg_kbps,
        egress_peak_kbps=body.egress_peak_kbps,
        egress_burst_kib=body.egress_burst_kib,
        trust_guest_rx_filters=body.trust_guest_rx_filters,
    )


def apply_pg_update(pg: DistributedPortGroup, body: DistributedPortGroupUpdate) -> None:
    """
    Mutate a ``DistributedPortGroup`` ORM instance with partial update fields.

    :param pg: target ORM port group.
    :param body: partial update request.
    """
    if body.clear_vlan:
        pg.vlan_mode = "none"
        pg.vlan_id = None
        pg.trunk_vlans = []
        pg.native_vlan_id = None

    if body.vlan_mode is not None:
        pg.vlan_mode = body.vlan_mode

    if body.vlan_id is not None:
        pg.vlan_id = body.vlan_id

    if body.trunk_vlans is not None:
        pg.trunk_vlans = list(dict.fromkeys(body.trunk_vlans))

    if body.native_vlan_id is not None:
        pg.native_vlan_id = body.native_vlan_id

    if body.clear_qos:
        pg.ingress_avg_kbps = None
        pg.ingress_peak_kbps = None
        pg.ingress_burst_kib = None

        pg.egress_avg_kbps = None
        pg.egress_peak_kbps = None
        pg.egress_burst_kib = None

    _apply_pg_qos_fields(pg, body)


def pg_input_from_model(pg: DistributedPortGroup) -> PortGroupSpecInput:
    """
    Convert an ORM ``DistributedPortGroup`` row to a pure domain ``PortGroupSpecInput``.

    :param pg: ORM port group row.
    """
    return PortGroupSpecInput(
        name=pg.name,
        is_default=pg.is_default,
        vlan_mode=pg.vlan_mode,
        vlan_id=pg.vlan_id,
        trunk_vlans=tuple(pg.trunk_vlans or ()),
        native_vlan_id=pg.native_vlan_id,
        ingress_avg_kbps=pg.ingress_avg_kbps,
        ingress_peak_kbps=pg.ingress_peak_kbps,
        ingress_burst_kib=pg.ingress_burst_kib,
        egress_avg_kbps=pg.egress_avg_kbps,
        egress_peak_kbps=pg.egress_peak_kbps,
        egress_burst_kib=pg.egress_burst_kib,
        trust_guest_rx_filters=pg.trust_guest_rx_filters,
    )


def switch_model_from_create(body: DistributedSwitchCreate) -> DistributedSwitch:
    """
    Build a ``DistributedSwitch`` ORM entity from validated API create input.

    :param body: vDS create request.
    :return: A ``DistributedSwitch`` ORM entity from validated API create input.
    """
    return DistributedSwitch(
        cluster_id=body.cluster_id,
        name=body.name,
        description=body.description.strip() if body.description and body.description.strip() else None,
        switch_type=body.switch_type,
        bridge_name=body.bridge_name,
        uplink_bond=body.uplink_bond,
        mtu=body.mtu,
        promiscuous_mode=body.promiscuous_mode,
        forged_transmits=body.forged_transmits,
        mac_changes=body.mac_changes,
        version=1,
    )


def apply_switch_update(switch: DistributedSwitch, body: DistributedSwitchUpdate) -> None:
    """
    Mutate editable properties of a ``DistributedSwitch`` ORM row and bump its revision.

    :param switch: target switch ORM instance.
    :param body: switch update payload.
    """
    if body.description is not None:
        switch.description = body.description.strip() or None

    if body.bridge_name is not None:
        switch.bridge_name = body.bridge_name

    if body.uplink_bond is not None:
        switch.uplink_bond = body.uplink_bond

    if body.mtu is not None:
        switch.mtu = body.mtu

    if body.promiscuous_mode is not None:
        switch.promiscuous_mode = body.promiscuous_mode

    if body.forged_transmits is not None:
        switch.forged_transmits = body.forged_transmits

    if body.mac_changes is not None:
        switch.mac_changes = body.mac_changes

    switch.version += 1


def compile_switch_spec(switch: DistributedSwitch, portgroups: list[DistributedPortGroup]) -> VirtualNetworkCreateSpec:
    """
    Build a host-ready ``VirtualNetworkCreateSpec`` for ``switch`` and its port groups.

    :param switch: ORM distributed switch row.
    :param portgroups: child port group rows.
    :return: A host-ready ``VirtualNetworkCreateSpec`` for ``switch`` and its port groups.
    """
    return compile_vds_network_spec(
        SwitchSpecInput(
            switch.name,
            switch.switch_type,
            switch.bridge_name,
            switch.mtu,
            SwitchSecurity(switch.promiscuous_mode, switch.forged_transmits, switch.mac_changes),
        ),
        [pg_input_from_model(pg) for pg in portgroups],
    )


def node_status_label(node: Node, now: datetime, policy: FreshnessPolicy) -> str:
    """
    Compute freshness connectivity label for ``node``.

    :param node: cluster node ORM instance.
    :param now: current UTC timestamp.
    :param policy: cluster node freshness thresholds.
    :return: Freshness connectivity label for ``node``.
    """
    degraded = bool(node.connection_error or node.host_error or node.hypervisor_error)
    return str(status_of(NodeFreshness(node.revoked, node.last_seen_at, degraded), now, policy))


@dataclass(frozen=True, slots=True)
class SwitchInventory:
    """
    Port groups, host reconciliation state, and participating nodes for switch views.
    """

    pgs: list[DistributedPortGroup]
    states: list[DistributedSwitchHostState]
    nodes_by_cluster: dict[UUID, list[Node]]


def build_switch_views(
    switches: list[DistributedSwitch],
    *,
    inventory: SwitchInventory,
    now: datetime,
    policy: FreshnessPolicy,
) -> list[DistributedSwitchView]:
    """
    Combine ORM switches, port groups, cluster nodes, and sync states into API views.

    :param switches: ORM distributed switch rows.
    :param inventory: related port groups, sync states and cluster node rows.
    :param now: current UTC timestamp.
    :param policy: cluster node freshness policy.
    """
    pg_map: dict[UUID, list[DistributedPortGroupView]] = {}
    for pg in inventory.pgs:
        pg_map.setdefault(pg.switch_id, []).append(DistributedPortGroupView.of(pg))

    state_map: dict[tuple[UUID, UUID], DistributedSwitchHostState] = {
        (st.switch_id, st.node_id): st for st in inventory.states
    }

    views: list[DistributedSwitchView] = []
    for sw in switches:
        host_views = [
            DistributedSwitchHostStateView.build(
                node=node,
                node_status=node_status_label(node, now, policy),
                switch_version=sw.version,
                state=state_map.get((sw.id, node.id)),
            )
            for node in inventory.nodes_by_cluster.get(sw.cluster_id, [])
        ]
        views.append(DistributedSwitchView.of(sw, portgroups=pg_map.get(sw.id, []), host_states=host_views))

    return views


def _apply_pg_qos_fields(pg: DistributedPortGroup, body: DistributedPortGroupUpdate) -> None:
    """
    Apply non-null ingress/egress QoS bounds and RX-filter trust override to ``pg``.

    :param pg: target ORM port group.
    :param body: partial update request.
    """
    if body.ingress_avg_kbps is not None:
        pg.ingress_avg_kbps = body.ingress_avg_kbps

    if body.ingress_peak_kbps is not None:
        pg.ingress_peak_kbps = body.ingress_peak_kbps

    if body.ingress_burst_kib is not None:
        pg.ingress_burst_kib = body.ingress_burst_kib

    if body.egress_avg_kbps is not None:
        pg.egress_avg_kbps = body.egress_avg_kbps

    if body.egress_peak_kbps is not None:
        pg.egress_peak_kbps = body.egress_peak_kbps

    if body.egress_burst_kib is not None:
        pg.egress_burst_kib = body.egress_burst_kib

    if body.trust_guest_rx_filters is not None:
        pg.trust_guest_rx_filters = body.trust_guest_rx_filters
