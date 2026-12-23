"""
Integration tests for Proactive HA, Distributed Power Management (DPM), KMS encryption, and Multi-Site Federation.
"""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from compute_support import HOST, PROJECT, LoopbackAgents, World, build_world
from harness import ORIGIN, LocalBackend
from httpx import AsyncClient

from virtbyte_backend.models import DEFAULT_CLUSTER_ID, ManagedVm, Node, StoragePool, VirtualDisk
from virtbyte_contracts.agent import (
    CAPABILITY_HOST_LIFECYCLE,
    CAPABILITY_LIVE_MIGRATION,
    CAPABILITY_STORAGE_ADMIN,
    CAPABILITY_VM_ACTIONS,
)
from virtbyte_contracts.host_lifecycle import HostEvacuateRequest, HostEvacuateResult
from virtbyte_contracts.kms import LibvirtSecretResult, LibvirtSecretSyncSpec
from virtbyte_contracts.observation import NodeObservation

type Json = dict[str, Any]


class _StubAdvAgents(LoopbackAgents):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.evacuated_nodes: list[str] = []
        self.applied_secrets: list[tuple[str, LibvirtSecretSyncSpec]] = []

    async def evacuate_host(self, endpoint: str, *, pin: bytes, spec: HostEvacuateRequest) -> HostEvacuateResult:
        self.evacuated_nodes.append(endpoint)
        return HostEvacuateResult(drained_vms=[uuid4()], remaining_running=[], maintenance_ready=True)

    async def apply_secret(self, endpoint: str, *, pin: bytes, spec: LibvirtSecretSyncSpec) -> LibvirtSecretResult:
        self.applied_secrets.append((endpoint, spec))
        return LibvirtSecretResult(secret_uuid=spec.secret_uuid, usage_name=spec.usage_name, defined=True)

    async def delete_secret(self, endpoint: str, *, pin: bytes, secret_uuid: UUID) -> None:
        return None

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


async def test_proactive_ha_and_dpm_consolidation_end_to_end(world: World) -> None:
    """
    Verify cluster policy toggles, DPM idle-host standby recommendation/apply, and Proactive HA evacuation.

    :param world: provisioned compute world.
    """
    async with world.local.services.database.transaction() as session:
        node2 = Node(
            cluster_id=DEFAULT_CLUSTER_ID,
            name="kvm-dpm-2",
            endpoint="https://10.8.8.2:8443",
            certificate_sha256=b"p" * 32,
        )
        session.add(node2)

    for nid in (world.node_id, node2.id):
        await world.local.services.nodes.record_observation(
            nid,
            NodeObservation.model_validate(
                {
                    "collected_at_unix_ms": 1_700_000_000_000,
                    "capabilities": [CAPABILITY_VM_ACTIONS, CAPABILITY_HOST_LIFECYCLE, CAPABILITY_LIVE_MIGRATION],
                    "host": HOST,
                    "hypervisor": {"driver": "QEMU", "libvirt_version": 1, "hypervisor_version": 1, "vms": []},
                }
            ),
        )

    headers = await _csrf(world.local.browser)
    stub = _StubAdvAgents(world.agents.executor)
    world.local.app.state.agents = stub

    pol_url = f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/resilience/policy"
    pol = await world.local.browser.put(
        pol_url,
        headers=headers,
        json={
            "ha_enabled": True,
            "drs_enabled": True,
            "proactive_ha_enabled": True,
            "proactive_ha_mode": "evacuate",
            "dpm_enabled": True,
            "dpm_mode": "manual",
            "dpm_min_active_hosts": 1,
            "dpm_utilization_low_percent": 30,
            "dpm_utilization_high_percent": 75,
        },
    )
    assert pol.status_code == 200 and pol.json()["proactive_ha_enabled"] is True

    eval_res = await world.local.browser.post(
        f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/resilience/dpm/evaluate",
        headers=headers,
    )
    assert eval_res.status_code == 200, eval_res.text
    recs = eval_res.json()["recommendations"]
    assert len(recs) == 1 and recs[0]["action"] == "enter_standby"

    apply_res = await world.local.browser.post(
        f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/resilience/dpm/recommendations/{recs[0]['id']}/apply",
        headers=headers,
    )
    assert apply_res.status_code == 200 and apply_res.json()["status"] == "APPLIED"

    dpm_hosts = (await world.local.browser.get(f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/resilience/dpm/hosts")).json()
    assert any(h["power_state"] == "standby" for h in dpm_hosts)

    sig_res = await world.local.browser.post(
        f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/resilience/proactive-ha/signals",
        headers=headers,
        json={
            "node_id": str(world.node_id),
            "signal_source": "agent_smart",
            "severity": "critical",
            "summary": "NVMe SMART critical warning bit set",
        },
    )
    assert sig_res.status_code == 200, sig_res.text
    assert sig_res.json()["action_taken"] == "evacuated" and sig_res.json()["evacuated_vms"] == 1
    assert len(stub.evacuated_nodes) >= 1


async def test_kms_key_rotation_host_push_disk_bind_and_federation_quorum(world: World) -> None:
    """
    Verify KMS key lifecycle, libvirt host secret distribution, disk binding, and multi-site federation quorum.

    :param world: provisioned compute world.
    """
    await world.local.services.nodes.record_observation(
        world.node_id,
        NodeObservation.model_validate(
            {
                "collected_at_unix_ms": 1_700_000_000_000,
                "capabilities": [CAPABILITY_VM_ACTIONS, CAPABILITY_STORAGE_ADMIN],
                "host": HOST,
                "hypervisor": {"driver": "QEMU", "libvirt_version": 1, "hypervisor_version": 1, "vms": []},
            }
        ),
    )

    async with world.local.services.database.transaction() as session:
        pool = StoragePool(
            node_id=world.node_id,
            pool_uuid=uuid4(),
            name="luks-pool",
            type="dir",
            state="running",
            capacity_bytes=100 << 30,
            allocation_bytes=0,
            available_bytes=80 << 30,
            first_seen_at=world.local.clock(),
        )
        session.add(pool)
        await session.flush()

        vm = ManagedVm(
            project_id=PROJECT,
            node_id=world.node_id,
            libvirt_uuid=uuid4(),
            name="kms-vm",
            display_name="kms-vm",
            vcpus=2,
            memory_bytes=2 << 30,
            origin="provisioned",
            adopted=True,
        )
        session.add(vm)
        await session.flush()

        disk = VirtualDisk(
            project_id=PROJECT,
            vm_id=vm.id,
            pool_id=pool.id,
            volume_name="kms-root.qcow2",
            role="root",
            slot=0,
            capacity_bytes=10 << 30,
        )
        session.add(disk)

    stub = _StubAdvAgents(world.agents.executor)
    world.local.app.state.agents = stub
    headers = await _csrf(world.local.browser)

    key_res = await world.local.browser.post(
        "/api/v1/enterprise/kms/keys",
        headers=headers,
        json={"name": "prod-vault-key", "provider": "vault", "key_alias": "transit/prod-vm"},
    )
    assert key_res.status_code == 201, key_res.text
    key_data = key_res.json()
    key_id = key_data["id"]
    assert "wrapped_dek_b64" not in key_data

    rot_res = await world.local.browser.post(f"/api/v1/enterprise/kms/keys/{key_id}/rotate", headers=headers)
    assert rot_res.status_code == 200
    assert rot_res.json()["key_fingerprint"] != key_data["key_fingerprint"]
    assert rot_res.json()["libvirt_secret_uuid"] == key_data["libvirt_secret_uuid"]

    push_res = await world.local.browser.post(f"/api/v1/enterprise/kms/keys/{key_id}/push-hosts", headers=headers)
    assert push_res.status_code == 200 and push_res.json()["pushed_nodes"] == 1
    assert len(stub.applied_secrets) == 1

    bind_res = await world.local.browser.post(
        f"/api/v1/enterprise/kms/disks/{disk.id}/bind",
        headers=headers,
        json={"kms_key_id": key_id, "format": "luks2", "push_secrets_to_hosts": True},
    )
    assert bind_res.status_code == 200 and bind_res.json()["format"] == "luks2"

    # Deleting a key bound to a disk must be refused.
    del_bound = await world.local.browser.delete(f"/api/v1/enterprise/kms/keys/{key_id}", headers=headers)
    assert del_bound.status_code == 409

    # Multi-site Federation CRUD + Quorum evaluation
    s1 = await world.local.browser.post(
        "/api/v1/enterprise/federation/sites",
        headers=headers,
        json={
            "name": "primary-dc1",
            "role": "primary",
            "region": "us-east-1",
            "api_url": "https://dc1.virtbyte.local:8000",
            "is_self": True,
        },
    )
    s2 = await world.local.browser.post(
        "/api/v1/enterprise/federation/sites",
        headers=headers,
        json={
            "name": "witness-dc3",
            "role": "witness",
            "region": "us-central-1",
            "api_url": "https://witness.virtbyte.local:8000",
            "is_self": False,
        },
    )
    assert s1.status_code == 201 and s2.status_code == 201

    hb = await world.local.browser.post(
        f"/api/v1/enterprise/federation/sites/{s1.json()['id']}/heartbeat",
        headers=headers,
        json={"status": "ONLINE", "sync_lag_seconds": 0},
    )
    assert hb.status_code == 200 and hb.json()["vm_count"] >= 1

    summary = (await world.local.browser.get("/api/v1/enterprise/federation/summary")).json()
    assert summary["has_quorum"] is True and summary["online_sites"] == 2
