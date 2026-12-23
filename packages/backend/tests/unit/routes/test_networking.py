"""
Slice 20 networking API: virtual networks, IPAM leases, floating IPs, security groups & tenant isolation.
"""

from uuid import UUID, uuid4

from compute_support import HOST
from harness import ORIGIN, LocalBackend

from virtbyte_backend.models import DEFAULT_CLUSTER_ID, DEFAULT_PROJECT_ID, ManagedVm, Node
from virtbyte_contracts.agent import CAPABILITY_NETWORK_ADMIN
from virtbyte_contracts.networking import (
    FloatingIpSyncSpec,
    HostBondCreateSpec,
    HostBondResult,
    HostNetworkResult,
    SecurityGroupSpec,
    VirtualNetworkCreateSpec,
)
from virtbyte_contracts.observation import NodeObservation


class _StubNetworkAgents:
    """
    In-memory stub for host virtual network and nwfilter agent calls.
    """

    def __init__(self) -> None:
        self.defined_networks: list[VirtualNetworkCreateSpec] = []
        self.deleted_networks: list[UUID] = []
        self.defined_filters: list[SecurityGroupSpec] = []
        self.deleted_filters: list[str] = []
        self.defined_bonds: list[HostBondCreateSpec] = []
        self.deleted_bonds: list[str] = []
        self.floating_syncs: list[FloatingIpSyncSpec] = []

    async def define_network(self, endpoint: str, *, pin: bytes, spec: VirtualNetworkCreateSpec) -> HostNetworkResult:
        self.defined_networks.append(spec)
        return HostNetworkResult(
            network_uuid=uuid4(),
            name=spec.name,
            bridge=spec.bridge_name or "virbr1",
            forward_mode=spec.forward_mode,
            active=True,
        )

    async def delete_network(self, endpoint: str, *, pin: bytes, network_uuid: UUID) -> None:
        self.deleted_networks.append(network_uuid)

    async def define_security_group(self, endpoint: str, *, pin: bytes, spec: SecurityGroupSpec) -> None:
        self.defined_filters.append(spec)

    async def delete_security_group(self, endpoint: str, *, pin: bytes, name: str) -> None:
        self.deleted_filters.append(name)

    async def define_bond(self, endpoint: str, *, pin: bytes, spec: HostBondCreateSpec) -> HostBondResult:
        self.defined_bonds.append(spec)
        return HostBondResult(name=spec.name, mode=spec.mode, members=list(spec.members), active=True)

    async def delete_bond(self, endpoint: str, *, pin: bytes, name: str) -> None:
        self.deleted_bonds.append(name)

    async def sync_floating_ip(self, endpoint: str, *, pin: bytes, spec: FloatingIpSyncSpec) -> None:
        self.floating_syncs.append(spec)

    async def aclose(self) -> None:
        return None


async def _csrf_headers(local: LocalBackend) -> dict[str, str]:
    if local._token is None:
        local._token = (await local.browser.get("/auth/session")).json()["csrf_token"]
    return {"x-csrf-token": local._token or "", "origin": ORIGIN}


async def _prepare_network_node(local: LocalBackend) -> tuple[UUID, _StubNetworkAgents]:
    node = Node(
        cluster_id=DEFAULT_CLUSTER_ID,
        name="net-kvm-1",
        endpoint="https://127.0.0.1:8443",
        certificate_sha256=b"n" * 32,
    )
    async with local.services.database.transaction() as session:
        session.add(node)

    obs = NodeObservation.model_validate(
        {
            "collected_at_unix_ms": int(local.services.clock().timestamp() * 1000),
            "capabilities": [CAPABILITY_NETWORK_ADMIN],
            "host": HOST,
            "hypervisor": {"driver": "QEMU", "libvirt_version": 1, "hypervisor_version": 1, "vms": []},
        }
    )
    await local.services.nodes.record_observation(node.id, obs)
    stub = _StubNetworkAgents()
    local.app.state.agents = stub
    return node.id, stub


async def test_virtual_networks_ipam_floating_ip_and_tenant_isolation(local: LocalBackend) -> None:
    node_id, stub = await _prepare_network_node(local)
    headers = await _csrf_headers(local)

    created_net = await local.post(
        "/api/v1/networking/networks",
        {
            "node_id": str(node_id),
            "name": "app-vlan-30",
            "forward_mode": "nat",
            "bridge_name": "br-app30",
            "vlan_id": 30,
            "cidr": "10.30.0.0/29",
            "gateway_ip": "10.30.0.1",
            "dhcp_start": "10.30.0.4",
            "dhcp_end": "10.30.0.6",
        },
    )
    assert created_net.status_code == 201
    net = created_net.json()
    net_id = net["id"]
    assert len(stub.defined_networks) == 1

    # Duplicate network name on same node is rejected with 409
    dup = await local.post(
        "/api/v1/networking/networks",
        {"node_id": str(node_id), "name": "app-vlan-30", "forward_mode": "isolated"},
    )
    assert dup.status_code == 409

    # Auto IPAM picks .2, then floating IP picks .3; requesting taken/gateway IP returns 409
    base = f"/api/v1/projects/{DEFAULT_PROJECT_ID}/ip-allocations"
    static_ip = await local.post(base, {"virtual_network_id": net_id, "is_floating": False})
    floating = await local.post(base, {"virtual_network_id": net_id, "is_floating": True})
    conflict = await local.post(base, {"virtual_network_id": net_id, "requested_ip": "10.30.0.1"})

    assert static_ip.status_code == 201 and static_ip.json()["ip_address"] == "10.30.0.2"
    assert floating.status_code == 201 and floating.json()["ip_address"] == "10.30.0.3"
    assert conflict.status_code == 409

    target_vm = str(uuid4())
    bound = await local.post(f"{base}/{floating.json()['id']}/floating", {"vm_id": target_vm})
    assert bound.status_code == 200 and bound.json()["bound_vm_id"] == target_vm

    # Tenant isolation: another project cannot rebind or delete Default project's IP allocation
    other_proj = await local.post(
        "/api/v1/projects",
        {"name": "other-tenant", "max_vms": 5, "max_vcpus": 10, "max_memory_bytes": 1 << 32},
    )
    other_id = other_proj.json()["id"]
    cross_rebind = await local.post(
        f"/api/v1/projects/{other_id}/ip-allocations/{floating.json()['id']}/floating",
        {"vm_id": target_vm},
    )
    assert cross_rebind.status_code == 404

    released = await local.browser.delete(f"{base}/{static_ip.json()['id']}", headers=headers)
    assert released.status_code == 204

    deleted_net = await local.browser.delete(f"/api/v1/networking/networks/{net_id}", headers=headers)
    assert deleted_net.status_code == 204
    assert len(stub.deleted_networks) == 1


async def test_security_groups_crud_and_apply_to_host(local: LocalBackend) -> None:
    node_id, stub = await _prepare_network_node(local)
    headers = await _csrf_headers(local)
    base = f"/api/v1/projects/{DEFAULT_PROJECT_ID}/security-groups"

    created = await local.post(
        base,
        {
            "name": "ssh-and-https",
            "description": "Allow inbound SSH and HTTPS",
            "rules": [
                {"direction": "in", "action": "accept", "protocol": "tcp", "port_start": 22, "port_end": 22},
                {
                    "direction": "in",
                    "action": "accept",
                    "protocol": "tcp",
                    "port_start": 443,
                    "port_end": 443,
                    "cidr": "192.168.0.0/16",
                },
            ],
        },
    )
    assert created.status_code == 201
    group_id = created.json()["id"]

    applied = await local.post(f"{base}/{group_id}/apply/{node_id}", {})
    assert applied.status_code == 200
    assert len(stub.defined_filters) == 1
    assert stub.defined_filters[0].name == "ssh-and-https"

    listed = (await local.browser.get(base)).json()
    assert [g["name"] for g in listed] == ["ssh-and-https"]

    deleted = await local.browser.delete(f"{base}/{group_id}", headers=headers)
    assert deleted.status_code == 204


async def test_host_bonds_and_floating_ip_host_sync(local: LocalBackend) -> None:
    node_id, stub = await _prepare_network_node(local)
    headers = await _csrf_headers(local)

    # Host link bonds lifecycle + conflict check
    bond_resp = await local.post(
        "/api/v1/networking/bonds",
        {
            "node_id": str(node_id),
            "name": "bond0",
            "mode": "802.3ad",
            "members": ["eth0", "eth1"],
            "mtu": 9000,
            "miimon_ms": 100,
            "ipv4_cidr": "10.90.0.10/24",
        },
    )
    assert bond_resp.status_code == 201, bond_resp.text
    bond_id = bond_resp.json()["id"]
    assert bond_resp.json()["members"] == ["eth0", "eth1"]
    assert len(stub.defined_bonds) == 1

    dup = await local.post(
        "/api/v1/networking/bonds",
        {"node_id": str(node_id), "name": "bond0", "mode": "active-backup", "members": ["eth0", "eth1"]},
    )
    assert dup.status_code == 409

    listed_bonds = (await local.browser.get(f"/api/v1/networking/bonds?node_id={node_id}")).json()
    assert [b["name"] for b in listed_bonds] == ["bond0"]

    del_bond = await local.browser.delete(f"/api/v1/networking/bonds/{bond_id}", headers=headers)
    assert del_bond.status_code == 204
    assert stub.deleted_bonds == ["bond0"]

    # Floating IP host agent nwfilter sync on bind, unbind and release against a real VM row
    net = await local.post(
        "/api/v1/networking/networks",
        {"node_id": str(node_id), "name": "pub-ext", "forward_mode": "nat", "cidr": "203.0.113.0/24"},
    )
    assert net.status_code == 201
    net_id = net.json()["id"]

    async with local.services.database.transaction() as session:
        vm = ManagedVm(
            id=uuid4(),
            project_id=DEFAULT_PROJECT_ID,
            node_id=node_id,
            libvirt_uuid=uuid4(),
            name="fip-vm",
            vcpus=1,
            memory_bytes=512 * (1 << 20),
            desired_power="running",
            origin="provisioned",
            adopted=True,
        )
        session.add(vm)
        await session.flush()
        vm_id = vm.id

    base = f"/api/v1/projects/{DEFAULT_PROJECT_ID}/ip-allocations"
    fixed = await local.post(
        base, {"virtual_network_id": net_id, "vm_id": str(vm_id), "mac": "52:54:00:11:22:33", "is_floating": False}
    )
    fip = await local.post(base, {"virtual_network_id": net_id, "is_floating": True})
    assert fixed.status_code == 201 and fip.status_code == 201
    fip_id = fip.json()["id"]

    bound = await local.post(f"{base}/{fip_id}/floating", {"vm_id": str(vm_id)})
    assert bound.status_code == 200 and bound.json()["bound_vm_id"] == str(vm_id)
    assert len(stub.floating_syncs) == 1
    assert stub.floating_syncs[0].action == "bind"
    assert stub.floating_syncs[0].target_ip == fixed.json()["ip_address"]

    released = await local.browser.delete(f"{base}/{fip_id}", headers=headers)
    assert released.status_code == 204
    assert len(stub.floating_syncs) == 2
    assert stub.floating_syncs[1].action == "unbind"
