"""
Agent tests verifying typed libvirtpy XML generation for Distributed Virtual Switches and Port Groups.
"""

from virtbyte_agent.services.networking import build_network_model
from virtbyte_contracts.networking import VdsPortGroupSpec, VirtualNetworkCreateSpec


def test_build_network_model_emits_typed_portgroups_vlan_trunk_qos_and_mtu() -> None:
    """
    Verify ``build_network_model`` constructs typed libvirtpy ``Network`` elements for vDS switches and port groups.
    """
    spec = VirtualNetworkCreateSpec(
        name="dvs-fabric",
        forward_mode="bridge",
        bridge_name="ovs-br0",
        mtu=9000,
        virtualport_type="openvswitch",
        trust_guest_rx_filters=False,
        portgroups=[
            VdsPortGroupSpec(
                name="pg-access-100",
                default=True,
                vlan_id=100,
                inbound_average_kbps=10_000,
                inbound_peak_kbps=25_000,
                inbound_burst_kib=1024,
                outbound_average_kbps=20_000,
                outbound_peak_kbps=40_000,
                outbound_burst_kib=2048,
                trust_guest_rx_filters=False,
            ),
            VdsPortGroupSpec(
                name="pg-trunk",
                trunk_vlan_ids=[10, 20, 30],
                native_vlan_id=10,
                trust_guest_rx_filters=True,
            ),
        ],
    )

    model = build_network_model(spec)
    assert model.mtu is not None and model.mtu.size == 9000
    assert model.virtualport is not None and model.virtualport.type == "openvswitch"
    assert model.trust_guest_rx_filters is False
    assert len(model.portgroups) == 2

    raw = model.to_xml()
    xml = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    assert "<mtu size=" in xml
    assert "openvswitch" in xml
    assert 'name="pg-access-100"' in xml
    assert 'trunk="yes"' in xml
    assert 'nativeMode="untagged"' in xml
    assert 'average="10000"' in xml
    assert 'average="20000"' in xml
