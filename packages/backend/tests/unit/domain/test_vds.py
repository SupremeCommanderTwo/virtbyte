"""
Pure domain tests for Distributed Virtual Switch port group validation and spec compilation.
"""

import pytest

from virtbyte_backend.domain.vds import (
    PortGroupSpecInput,
    SwitchSecurity,
    SwitchSpecInput,
    compile_vds_network_spec,
    validate_portgroup_input,
)


def _pg(
    *,
    name: str = "pg-test",
    is_default: bool = False,
    vlan_mode: str = "none",
    vlan_id: int | None = None,
    trunk_vlans: tuple[int, ...] = (),
    native_vlan_id: int | None = None,
    ingress_avg_kbps: int | None = None,
    ingress_peak_kbps: int | None = None,
    egress_avg_kbps: int | None = None,
    egress_peak_kbps: int | None = None,
) -> PortGroupSpecInput:
    return PortGroupSpecInput(
        name=name,
        is_default=is_default,
        vlan_mode=vlan_mode,
        vlan_id=vlan_id,
        trunk_vlans=trunk_vlans,
        native_vlan_id=native_vlan_id,
        ingress_avg_kbps=ingress_avg_kbps,
        ingress_peak_kbps=ingress_peak_kbps,
        ingress_burst_kib=None,
        egress_avg_kbps=egress_avg_kbps,
        egress_peak_kbps=egress_peak_kbps,
        egress_burst_kib=None,
        trust_guest_rx_filters=None,
    )


def test_validate_portgroup_input_enforces_vlan_and_qos_invariants() -> None:
    """
    Verify port group validator accepts valid access/trunk/QoS setups and rejects conflicting bounds.
    """
    validate_portgroup_input(_pg(vlan_mode="none"))
    validate_portgroup_input(_pg(vlan_mode="access", vlan_id=100, ingress_avg_kbps=10_000, ingress_peak_kbps=20_000))
    validate_portgroup_input(_pg(vlan_mode="trunk", trunk_vlans=(10, 20, 30), native_vlan_id=10))

    with pytest.raises(ValueError, match="requires vlan_id"):
        validate_portgroup_input(_pg(vlan_mode="access", vlan_id=None))

    with pytest.raises(ValueError, match="cannot define trunk_vlans"):
        validate_portgroup_input(_pg(vlan_mode="access", vlan_id=100, trunk_vlans=(100,)))

    with pytest.raises(ValueError, match="at least one trunk"):
        validate_portgroup_input(_pg(vlan_mode="trunk", trunk_vlans=()))

    with pytest.raises(ValueError, match="belong to trunk_vlans"):
        validate_portgroup_input(_pg(vlan_mode="trunk", trunk_vlans=(10, 20), native_vlan_id=99))

    with pytest.raises(ValueError, match="cannot specify access or trunk"):
        validate_portgroup_input(_pg(vlan_mode="none", vlan_id=50))

    with pytest.raises(ValueError, match="ingress_peak_kbps"):
        validate_portgroup_input(_pg(ingress_avg_kbps=50_000, ingress_peak_kbps=10_000))

    with pytest.raises(ValueError, match="egress_peak_kbps"):
        validate_portgroup_input(_pg(egress_avg_kbps=50_000, egress_peak_kbps=10_000))


def test_compile_vds_network_spec_builds_ovs_mtu_qos_and_rx_policy() -> None:
    """
    Verify vDS compilation produces accurate forward mode, OVS virtualport, MTU, RX filters, and port groups.
    """
    spec = compile_vds_network_spec(
        SwitchSpecInput("dvs-core", "openvswitch", "ovs-br0", 9000, SwitchSecurity(False, False, False)),
        [
            _pg(name="pg-app", is_default=True, vlan_mode="access", vlan_id=120, ingress_avg_kbps=25_000),
            _pg(name="pg-trunk", vlan_mode="trunk", trunk_vlans=(10, 20, 20), native_vlan_id=10),
        ],
    )

    assert spec.name == "dvs-core"
    assert spec.forward_mode == "bridge"
    assert spec.bridge_name == "ovs-br0"
    assert spec.virtualport_type == "openvswitch"
    assert spec.mtu == 9000
    assert spec.trust_guest_rx_filters is False
    assert len(spec.portgroups) == 2
    assert spec.portgroups[0].default is True and spec.portgroups[0].vlan_id == 120
    assert spec.portgroups[1].trunk_vlan_ids == [10, 20] and spec.portgroups[1].native_vlan_id == 10
