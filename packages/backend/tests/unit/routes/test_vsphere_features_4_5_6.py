"""
Route & service integration tests for vSphere Snapshot Tree, vLCM Host Compliance, and Nested Inventory Folders.
"""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from compute_support import HOST, PROJECT, LoopbackAgents, World, build_world, key
from harness import ORIGIN, LocalBackend, local_settings, running_backend
from httpx import AsyncClient
from provision_support import request_body
from sqlalchemy import select

from virtbyte_backend.domain.role_defaults import ROLE_OPERATOR_ID
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import (
    DEFAULT_CLUSTER_ID,
    DEFAULT_PROJECT_ID,
    FolderItem,
    HostPatchRun,
    IdentityUser,
    ImageVersion,
    ManagedVm,
    Node,
    OperationTask,
    ProjectMembership,
    VmTemplate,
)
from virtbyte_backend.security.passwords import hash_password
from virtbyte_backend.services.identity import LOCAL_ACCOUNT_ISSUER
from virtbyte_contracts.agent import CAPABILITY_HOST_LIFECYCLE, CAPABILITY_SNAPSHOT, CAPABILITY_VM_ACTIONS
from virtbyte_contracts.commands import CommandOutcome, CommandResponse
from virtbyte_contracts.host_lifecycle import (
    HostEvacuateRequest,
    HostEvacuateResult,
    HostPatchApplySpec,
    HostPatchResult,
)
from virtbyte_contracts.observation import NodeObservation

type Json = dict[str, Any]
BASE = f"/api/v1/projects/{DEFAULT_PROJECT_ID}"


class _StubComplianceAgents(LoopbackAgents):
    def __init__(self, *args: Any, fail_patch: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fail_patch = fail_patch
        self.evacuate_calls: list[HostEvacuateRequest] = []
        self.patch_apply_calls: list[HostPatchApplySpec] = []

    async def evacuate_host(self, endpoint: str, *, pin: bytes, spec: HostEvacuateRequest) -> HostEvacuateResult:
        self.evacuate_calls.append(spec)
        return HostEvacuateResult(drained_vms=[uuid4()], remaining_running=[], maintenance_ready=True)

    async def apply_host_patches(self, endpoint: str, *, pin: bytes, spec: HostPatchApplySpec) -> HostPatchResult:
        self.patch_apply_calls.append(spec)
        if self.fail_patch:
            raise AgentError("package transaction failed")

        return HostPatchResult(
            stage=spec.stage,
            status="completed",
            kernel_release="6.12.0-kvm",
            libvirt_version=10010000,
            hypervisor_version=9001000,
            reboot_required=False,
            message=f"stage {spec.stage} ok",
        )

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


async def test_snapshot_tree_branching_reparenting_and_delete_all(cloud: Any) -> None:
    """
    Verify parent/child snapshot tree links, revert/branch is_current updates, reparent-on-delete, and delete-all.

    :param cloud: multi-site local cloud test harness.
    """
    prov = await cloud.local.post(f"{BASE}/provision", request_body(cloud.sites[0]), key())
    assert prov.status_code == 202
    await cloud.run()
    await cloud.sites[0].report()
    vm_id = prov.json()["vm_id"]

    async def get_vm() -> Json:
        items: list[Json] = (await cloud.local.browser.get(f"{BASE}/vms")).json()["items"]
        [found] = [item for item in items if item["id"] == vm_id]
        return found

    async def get_snaps() -> dict[str, Json]:
        rows: list[Json] = (await cloud.local.browser.get(f"{BASE}/vms/{vm_id}/snapshots")).json()
        return {row["name"]: row for row in rows}

    async def take(name: str) -> None:
        current_vm = await get_vm()
        res = await cloud.local.post(
            f"{BASE}/vms/{vm_id}/snapshots",
            {"expected_generation": current_vm["generation"], "name": name},
            key(),
        )
        assert res.status_code == 202, res.text
        await cloud.run()
        await cloud.sites[0].report()

    await take("snap-1")
    await take("snap-2")
    await take("snap-3")
    snaps = await get_snaps()
    assert snaps["snap-1"]["parent_id"] is None and snaps["snap-1"]["is_current"] is False
    assert snaps["snap-2"]["parent_id"] == snaps["snap-1"]["id"] and snaps["snap-2"]["is_current"] is False
    assert snaps["snap-3"]["parent_id"] == snaps["snap-2"]["id"] and snaps["snap-3"]["is_current"] is True

    vm_now = await get_vm()
    rev = await cloud.local.post(
        f"{BASE}/vms/{vm_id}/snapshots/{snaps['snap-1']['id']}/revert",
        {"expected_generation": vm_now["generation"], "confirmation_name": "snap-1"},
        key(),
    )
    assert rev.status_code == 202
    await cloud.run()
    await cloud.sites[0].report()
    assert (await get_snaps())["snap-1"]["is_current"] is True

    await take("snap-4")
    snaps = await get_snaps()
    assert snaps["snap-4"]["parent_id"] == snaps["snap-1"]["id"]
    assert snaps["snap-4"]["is_current"] is True

    vm_now = await get_vm()
    del_mid = await cloud.local.post(
        f"{BASE}/vms/{vm_id}/snapshots/{snaps['snap-2']['id']}/delete",
        {"expected_generation": vm_now["generation"]},
        key(),
    )
    assert del_mid.status_code == 202
    await cloud.run()
    await cloud.sites[0].report()
    after_mid_delete = await get_snaps()
    assert "snap-2" not in after_mid_delete
    assert after_mid_delete["snap-3"]["parent_id"] == snaps["snap-1"]["id"]

    # Create one failed snapshot row so delete-all exercises BOTH failed purge and READY leaf queue.
    vm_now = await get_vm()
    doomed = await cloud.local.post(
        f"{BASE}/vms/{vm_id}/snapshots",
        {"expected_generation": vm_now["generation"], "name": "doomed-leaf"},
        key(),
    )
    assert doomed.status_code == 202
    async with cloud.local.services.database.transaction() as session:
        cmd_id = (
            await session.scalars(select(OperationTask.command_id).where(OperationTask.kind == "snapshot_create"))
        ).all()[-1]

    cloud.fleet.scripted = [
        CommandResponse(command_id=cmd_id, outcome=CommandOutcome.FAILED, stage="test", message="failed test")
    ]
    await cloud.run()

    vm_now = await get_vm()
    headers = await _csrf(cloud.local.browser)
    consolidate = await cloud.local.browser.post(
        f"{BASE}/vms/{vm_id}/snapshots/delete-all",
        headers={**headers, "Idempotency-Key": "consolidate-step-1"},
        json={"expected_generation": vm_now["generation"]},
    )
    assert consolidate.status_code == 200, consolidate.text
    payload = consolidate.json()
    assert payload["removed_failed_count"] == 1
    assert payload["queued"] is not None
    await cloud.run()
    await cloud.sites[0].report()
    remaining_names = set(await get_snaps())
    assert "doomed-leaf" not in remaining_names
    assert len(remaining_names) == 2


async def test_cluster_compliance_drift_scan_and_rolling_remediation(world: World) -> None:
    """
    Verify vLCM cluster baseline profile CRUD, drift scan detection, and rolling remediation sweep.

    :param world: provisioned compute test world.
    """
    await world.local.services.nodes.record_observation(
        world.node_id,
        NodeObservation.model_validate(
            {
                "collected_at_unix_ms": 1_700_000_000_000,
                "capabilities": [CAPABILITY_VM_ACTIONS, CAPABILITY_HOST_LIFECYCLE],
                "host": HOST,
                "hypervisor": {"driver": "QEMU", "libvirt_version": 1, "hypervisor_version": 1, "vms": []},
            }
        ),
    )

    async with world.local.services.database.transaction() as session:
        session.add(
            HostPatchRun(
                node_id=world.node_id,
                actor="scheduler",
                action="check",
                state="SUCCEEDED",
                reboot_required=False,
                packages=[{"name": "openssl", "security": True}],
            )
        )

    headers = await _csrf(world.local.browser)
    profile_url = f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/compliance/profile"
    put_res = await world.local.browser.put(
        profile_url,
        headers=headers,
        json={
            "require_kvm": True,
            "required_pools": ["missing-shared-pool"],
            "required_networks": ["missing-vlan"],
            "required_capabilities": [CAPABILITY_HOST_LIFECYCLE],
            "max_pending_security_patches": 0,
            "auto_evacuate": True,
        },
    )
    assert put_res.status_code == 200, put_res.text

    scan_res = await world.local.browser.post(
        f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/compliance/scan",
        headers=headers,
    )
    assert scan_res.status_code == 200, scan_res.text
    report = scan_res.json()
    assert report["drifted_count"] == 1
    assert report["compliant_count"] == 0
    [node_drift] = report["nodes"]
    assert node_drift["needs_patching"] is True
    assert node_drift["pending_security_patches"] == 1
    assert any("missing-shared-pool" in r for r in node_drift["drift_reasons"])
    assert any("missing-vlan" in r for r in node_drift["drift_reasons"])

    stub = _StubComplianceAgents(world.agents.executor)
    world.local.app.state.agents = stub
    rem_res = await world.local.browser.post(
        f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/compliance/remediate",
        headers=headers,
        json={"reason": "weekly security sweep", "stage": "complete", "reboot_if_needed": False},
    )
    assert rem_res.status_code == 200, rem_res.text
    run = rem_res.json()
    assert run["status"] == "SUCCEEDED", run["results"]
    assert run["nodes_remediated"] == 1
    assert run["nodes_failed"] == 0
    assert run["results"][0]["evacuated_vms"] == 1
    assert len(stub.evacuate_calls) == 1
    assert len(stub.patch_apply_calls) == 1 and stub.patch_apply_calls[0].stage == "complete"

    # Node automatically exited maintenance because reboot_required=False
    node_after = (await world.local.browser.get(f"/api/v1/nodes/{world.node_id}")).json()
    assert node_after["summary"]["maintenance"] is False

    history = await world.local.browser.get(f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/compliance/remediations")
    assert history.status_code == 200 and len(history.json()) == 1

    # Verify failing agent stops sweep cleanly and marks FAILED
    world.local.app.state.agents = _StubComplianceAgents(world.agents.executor, fail_patch=True)
    failed_res = await world.local.browser.post(
        f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/compliance/remediate",
        headers=headers,
        json={"reason": "failing sweep", "stage": "complete"},
    )
    assert failed_res.status_code == 200 and failed_res.json()["status"] == "FAILED"


async def test_nested_inventory_folders_cycle_guard_and_subtree_bulk_rbac(database_url: str) -> None:
    """
    Verify nested folder CRUD, cycle rejection, item placement, and own-scoped subtree bulk VM actions.

    :param database_url: ephemeral PostgreSQL database URL.
    """
    settings = local_settings(database_url, local_require_login=True)
    async with running_backend(settings) as backend:
        async with backend.services.database.transaction() as session:
            alice = IdentityUser(
                issuer=LOCAL_ACCOUNT_ISSUER,
                subject="alice-f",
                username="alice-f",
                display_name="Alice Folder",
                password_hash=hash_password("pass1234"),
                platform_admin=False,
            )
            bob = IdentityUser(
                issuer=LOCAL_ACCOUNT_ISSUER,
                subject="bob-f",
                username="bob-f",
                display_name="Bob Folder",
                password_hash=hash_password("pass1234"),
                platform_admin=False,
            )
            node = Node(
                cluster_id=DEFAULT_CLUSTER_ID,
                name="kvm-folders-1",
                endpoint="https://127.0.0.1:8443",
                certificate_sha256=b"f" * 32,
            )
            session.add_all([alice, bob, node])
            await session.flush()

            session.add(ProjectMembership(project_id=PROJECT, user_id=alice.id, role_id=ROLE_OPERATOR_ID, scope="own"))

            alice_vm = ManagedVm(
                project_id=PROJECT,
                owner_user_id=alice.id,
                node_id=node.id,
                libvirt_uuid=uuid4(),
                name="alice-folder-vm",
                display_name="alice-folder-vm",
                vcpus=1,
                memory_bytes=1 << 30,
                origin="provisioned",
                adopted=True,
            )
            bob_vm = ManagedVm(
                project_id=PROJECT,
                owner_user_id=bob.id,
                node_id=node.id,
                libvirt_uuid=uuid4(),
                name="bob-folder-vm",
                display_name="bob-folder-vm",
                vcpus=1,
                memory_bytes=1 << 30,
                origin="provisioned",
                adopted=True,
            )
            img = ImageVersion(
                project_id=PROJECT,
                owner_user_id=alice.id,
                name="ubuntu",
                source_sha256="a" * 64,
                source_bytes=1024,
            )
            session.add(img)
            await session.flush()

            tpl = VmTemplate(
                project_id=PROJECT,
                owner_user_id=alice.id,
                name="ubuntu-gold",
                image_version_id=img.id,
                vcpus=2,
                memory_mib=2048,
                disk_gib=20,
            )
            session.add_all([alice_vm, bob_vm, tpl])

        await backend.services.nodes.record_observation(
            node.id,
            NodeObservation.model_validate(
                {
                    "collected_at_unix_ms": 1_700_000_000_000,
                    "capabilities": [CAPABILITY_VM_ACTIONS, CAPABILITY_SNAPSHOT],
                    "host": HOST,
                    "hypervisor": {"driver": "QEMU", "libvirt_version": 1, "hypervisor_version": 1, "vms": []},
                }
            ),
        )

        client = backend.browser()
        try:
            login = await client.post("/auth/local/login", json={"username": "alice-f", "password": "pass1234"})
            assert login.status_code == 200
            headers = {"x-csrf-token": login.json()["csrf_token"], "origin": ORIGIN}

            prod = await client.post(f"{BASE}/folders", headers=headers, json={"name": "Production", "kind": "mixed"})
            assert prod.status_code == 201
            prod_id = prod.json()["id"]

            payments = await client.post(
                f"{BASE}/folders",
                headers=headers,
                json={"name": "Payments", "kind": "vm", "parent_id": prod_id},
            )
            assert payments.status_code == 201 and payments.json()["path"] == "Production / Payments"
            pay_id = payments.json()["id"]

            # Moving Production inside its child Payments must fail cycle validation.
            cycle = await client.put(
                f"{BASE}/folders/{prod_id}",
                headers=headers,
                json={"parent_id": pay_id, "move_to_root": False},
            )
            assert cycle.status_code == 422

            # Alice (scope=own) can place her own VM & template, but gets 403 trying to move Bob's VM.
            forbidden_place = await client.post(
                f"{BASE}/folders/items",
                headers=headers,
                json={"folder_id": pay_id, "resource_kind": "vm", "resource_id": str(bob_vm.id)},
            )
            assert forbidden_place.status_code == 403

            for resource_kind, resource_id, folder_id in (
                ("vm", str(alice_vm.id), prod_id),
                ("template", str(tpl.id), prod_id),
            ):
                placed = await client.post(
                    f"{BASE}/folders/items",
                    headers=headers,
                    json={"folder_id": folder_id, "resource_kind": resource_kind, "resource_id": resource_id},
                )
                assert placed.status_code == 200

            async with backend.services.database.transaction() as session:
                session.add(
                    FolderItem(
                        project_id=PROJECT,
                        folder_id=UUID(pay_id),
                        resource_kind="vm",
                        resource_id=bob_vm.id,
                    )
                )

            tree = await client.get(f"{BASE}/folders")
            assert tree.status_code == 200 and len(tree.json()["items"]) == 3

            # Bulk start on parent /Production sees both Alice's VM (queued) and Bob's nested VM (skipped for own-scope)
            bulk = await client.post(
                f"{BASE}/folders/{prod_id}/bulk-vm-action",
                headers={**headers, "Idempotency-Key": "folder-bulk-1"},
                json={"operation": "start", "reason": "morning scale up"},
            )
            assert bulk.status_code == 200, bulk.text
            res = bulk.json()
            assert [q["vm_id"] for q in res["queued"]] == [str(alice_vm.id)]
            assert [s["vm_id"] for s in res["skipped"]] == [str(bob_vm.id)]

            del_parent = await client.delete(f"{BASE}/folders/{prod_id}", headers=headers)
            assert del_parent.status_code == 204
            empty_tree = (await client.get(f"{BASE}/folders")).json()
            assert empty_tree["folders"] == [] and empty_tree["items"] == []
        finally:
            await client.aclose()


async def test_folder_observation_overrides_desired_state(world: World) -> None:
    from virtbyte_backend.models import DiscoveredVm, InventoryFolder
    from virtbyte_backend.repositories.folders import FolderRepository

    async with world.local.services.database.transaction() as session:
        folder = InventoryFolder(project_id=PROJECT, name="snapshots", kind="vm")
        vm = ManagedVm(
            project_id=PROJECT,
            node_id=world.node_id,
            libvirt_uuid=world.guest,
            name="web",
            vcpus=1,
            memory_bytes=1 << 30,
            desired_power="stopped",
        )
        session.add_all([folder, vm])
        await session.flush()
        session.add(FolderItem(project_id=PROJECT, folder_id=folder.id, resource_kind="vm", resource_id=vm.id))
        guest = await session.scalar(
            select(DiscoveredVm).where(DiscoveredVm.node_id == world.node_id, DiscoveredVm.domain_uuid == world.guest)
        )
        assert guest is not None
        guest.state = "running"
        await session.flush()
        assert await FolderRepository(session).vms_in_folders(PROJECT, {folder.id}) == [(vm, "running")]
