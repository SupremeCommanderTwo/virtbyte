"""
Integration tests for cluster Distributed Virtual Switches (vDS), Port Groups, and host reconciliation.
"""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from compute_support import HOST, PROJECT, LoopbackAgents, World, build_world
from harness import ORIGIN, LocalBackend, local_settings, running_backend
from httpx import AsyncClient

from virtbyte_backend.domain.role_defaults import ROLE_OPERATOR_ID
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import DEFAULT_CLUSTER_ID, IdentityUser, Node, ProjectMembership
from virtbyte_backend.security.passwords import hash_password
from virtbyte_backend.services.identity import LOCAL_ACCOUNT_ISSUER
from virtbyte_contracts.agent import CAPABILITY_NETWORK_ADMIN
from virtbyte_contracts.networking import HostNetworkResult, VirtualNetworkCreateSpec
from virtbyte_contracts.observation import NodeObservation

type Json = dict[str, Any]


class _StubVdsAgents(LoopbackAgents):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.defined: list[tuple[str, VirtualNetworkCreateSpec]] = []
        self.deleted: list[tuple[str, UUID]] = []
        self.failing_endpoints: set[str] = set()

    async def define_network(self, endpoint: str, *, pin: bytes, spec: VirtualNetworkCreateSpec) -> HostNetworkResult:
        if endpoint in self.failing_endpoints:
            raise AgentError("node agent unreachable during vDS push")

        self.defined.append((endpoint, spec))
        return HostNetworkResult(
            network_uuid=uuid4(),
            name=spec.name,
            bridge=spec.bridge_name,
            forward_mode=spec.forward_mode,
            active=True,
        )

    async def delete_network(self, endpoint: str, *, pin: bytes, network_uuid: UUID) -> None:
        self.deleted.append((endpoint, network_uuid))

    async def aclose(self) -> None:
        return None


@pytest.fixture
async def world(local: LocalBackend, tmp_path: Path) -> AsyncIterator[World]:
    built = await build_world(local, tmp_path)
    yield built
    built.journal.close()


async def _csrf(client: AsyncClient) -> dict[str, str]:
    token = (await client.get("/auth/session")).json()["csrf_token"]
    return {"x-csrf-token": token or "", "origin": ORIGIN}


async def test_vds_lifecycle_portgroups_and_cluster_reconciliation(world: World) -> None:
    """
    Verify vDS creation pushes across active cluster nodes, tracks version drift,
    handles partial failure, and cleans up on delete.

    :param world: provisioned compute world.
    """
    async with world.local.services.database.transaction() as session:
        node2 = Node(
            cluster_id=DEFAULT_CLUSTER_ID,
            name="kvm-vds-2",
            endpoint="https://10.9.9.2:8443",
            certificate_sha256=b"d" * 32,
        )
        session.add(node2)

    for nid in (world.node_id, node2.id):
        await world.local.services.nodes.record_observation(
            nid,
            NodeObservation.model_validate(
                {
                    "collected_at_unix_ms": 1_700_000_000_000,
                    "capabilities": [CAPABILITY_NETWORK_ADMIN],
                    "host": HOST,
                    "hypervisor": {"driver": "QEMU", "libvirt_version": 1, "hypervisor_version": 1, "vms": []},
                }
            ),
        )

    stub = _StubVdsAgents(world.agents.executor)
    world.local.app.state.agents = stub
    headers = await _csrf(world.local.browser)

    create_res = await world.local.browser.post(
        "/api/v1/networking/vds",
        headers=headers,
        json={
            "cluster_id": str(DEFAULT_CLUSTER_ID),
            "name": "dvs-prod",
            "description": "Cluster production vDS",
            "switch_type": "openvswitch",
            "bridge_name": "ovs-br0",
            "mtu": 9000,
            "promiscuous_mode": False,
            "forged_transmits": False,
            "mac_changes": False,
            "reconcile_immediately": True,
            "portgroups": [
                {
                    "name": "pg-app",
                    "is_default": True,
                    "vlan_mode": "access",
                    "vlan_id": 120,
                    "ingress_avg_kbps": 10000,
                    "ingress_peak_kbps": 20000,
                    "ingress_burst_kib": 1024,
                },
                {
                    "name": "pg-trunk",
                    "vlan_mode": "trunk",
                    "trunk_vlans": [10, 20, 30],
                    "native_vlan_id": 10,
                },
            ],
        },
    )
    assert create_res.status_code == 201, create_res.text
    created = create_res.json()
    switch_id = created["id"]
    assert created["version"] == 1
    assert len(created["portgroups"]) == 2
    assert len(stub.defined) == 2
    assert all(st["in_sync"] is True and st["status"] == "SYNCED" for st in created["host_states"])

    # Updating MTU & adding another port group increments version and marks hosts out-of-sync until reconcile.
    upd_res = await world.local.browser.put(
        f"/api/v1/networking/vds/{switch_id}",
        headers=headers,
        json={"mtu": 8900, "forged_transmits": True},
    )
    assert upd_res.status_code == 200 and upd_res.json()["version"] == 2

    pg_add = await world.local.browser.post(
        f"/api/v1/networking/vds/{switch_id}/portgroups",
        headers=headers,
        json={"name": "pg-db", "vlan_mode": "access", "vlan_id": 130},
    )
    assert pg_add.status_code == 201
    pg_db_id = pg_add.json()["id"]

    pg_upd = await world.local.browser.put(
        f"/api/v1/networking/vds/{switch_id}/portgroups/{pg_db_id}",
        headers=headers,
        json={"vlan_id": 135, "egress_avg_kbps": 50000, "egress_peak_kbps": 100000},
    )
    assert pg_upd.status_code == 200 and pg_upd.json()["vlan_id"] == 135

    listed = (await world.local.browser.get("/api/v1/networking/vds")).json()
    assert listed[0]["version"] == 4
    assert all(st["in_sync"] is False for st in listed[0]["host_states"])

    # Simulate partial cluster failure on node2 during reconciliation.
    stub.failing_endpoints.add(node2.endpoint)
    stub.defined.clear()
    rec_res = await world.local.browser.post(f"/api/v1/networking/vds/{switch_id}/reconcile", headers=headers)
    assert rec_res.status_code == 200
    rec = rec_res.json()
    assert (rec["synced_count"], rec["failed_count"], rec["switch_version"]) == (1, 1, 4)

    # Clear failure, re-reconcile, then delete switch and verify host libvirt networks are cleaned up.
    stub.failing_endpoints.clear()
    rec_ok = await world.local.browser.post(f"/api/v1/networking/vds/{switch_id}/reconcile", headers=headers)
    assert rec_ok.status_code == 200 and rec_ok.json()["synced_count"] == 2

    del_res = await world.local.browser.delete(f"/api/v1/networking/vds/{switch_id}", headers=headers)
    assert del_res.status_code == 204
    assert len(stub.deleted) == 2
    assert (await world.local.browser.get("/api/v1/networking/vds")).json() == []


async def test_vds_rbac_allows_operator_read_and_forbids_mutations(database_url: str) -> None:
    """
    Verify project operators can read vDS topology while write operations remain restricted to platform admins.

    :param database_url: ephemeral PostgreSQL database URL.
    """
    settings = local_settings(database_url, local_require_login=True)
    async with running_backend(settings) as backend:
        async with backend.services.database.transaction() as session:
            viewer = IdentityUser(
                issuer=LOCAL_ACCOUNT_ISSUER,
                subject="vds-op",
                username="vds-op",
                display_name="VDS Operator",
                password_hash=hash_password("pass1234"),
                platform_admin=False,
            )
            session.add(viewer)
            await session.flush()
            session.add(ProjectMembership(project_id=PROJECT, user_id=viewer.id, role_id=ROLE_OPERATOR_ID, scope="all"))

        client = backend.browser()
        try:
            unauth = await client.get("/api/v1/networking/vds")
            assert unauth.status_code == 401

            login = await client.post("/auth/local/login", json={"username": "vds-op", "password": "pass1234"})
            assert login.status_code == 200
            headers = {"x-csrf-token": login.json()["csrf_token"], "origin": ORIGIN}

            assert (await client.get("/api/v1/networking/vds")).status_code == 200
            denied = await client.post(
                "/api/v1/networking/vds",
                headers=headers,
                json={"cluster_id": str(DEFAULT_CLUSTER_ID), "name": "dvs-blocked", "bridge_name": "br-x"},
            )
            assert denied.status_code == 403

            for permission, expected in (("vm.operate", 403), ("vm.adopt", 200)):
                async with backend.services.database.transaction() as session:
                    membership = await session.get(ProjectMembership, (PROJECT, viewer.id))
                    assert membership is not None
                    membership.role_id = None
                    membership.permissions = [permission]

                for path in ("/api/v1/networking/vds", "/api/v1/networks", "/api/v1/storage/pools"):
                    assert (await client.get(path)).status_code == expected
        finally:
            await client.aclose()
