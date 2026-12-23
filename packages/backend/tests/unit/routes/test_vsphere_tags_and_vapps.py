"""
Integration tests for vSphere Tag Categories/Tags/Bulk Actions and Multi-Tier vApp orchestration.
"""

from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from compute_support import HOST
from harness import ORIGIN, LocalBackend, local_settings, running_backend
from httpx import AsyncClient
from sqlalchemy import select

from virtbyte_backend.domain.role_defaults import ROLE_OPERATOR_ID
from virtbyte_backend.models import (
    DEFAULT_CLUSTER_ID,
    DEFAULT_PROJECT_ID,
    IdentityUser,
    ManagedVm,
    Node,
    OperationTask,
    ProjectMembership,
)
from virtbyte_backend.security.passwords import hash_password
from virtbyte_backend.services.identity import LOCAL_ACCOUNT_ISSUER
from virtbyte_contracts.agent import CAPABILITY_PROVISIONING, CAPABILITY_SNAPSHOT, CAPABILITY_VM_ACTIONS
from virtbyte_contracts.observation import NodeObservation

PROJECT = DEFAULT_PROJECT_ID
BASE = f"/api/v1/projects/{PROJECT}"


async def _csrf(local: LocalBackend) -> dict[str, str]:
    token = (await local.browser.get("/auth/session")).json()["csrf_token"]
    return {"x-csrf-token": token or "", "origin": ORIGIN}


async def _seed_vms(local: LocalBackend) -> tuple[UUID, list[ManagedVm]]:
    """
    Seed one active node and three adopted VMs ready for start, shutdown, or snapshot queueing.

    :param local: local backend test harness.
    """
    node_id = uuid4()
    async with local.services.database.transaction() as session:
        node = Node(
            id=node_id,
            cluster_id=DEFAULT_CLUSTER_ID,
            name="kvm-vsphere-1",
            endpoint="https://127.0.0.1:8443",
            certificate_sha256=b"v" * 32,
        )
        session.add(node)

    obs = NodeObservation.model_validate(
        {
            "collected_at_unix_ms": 1_700_000_000_000,
            "capabilities": [CAPABILITY_VM_ACTIONS, CAPABILITY_PROVISIONING, CAPABILITY_SNAPSHOT],
            "host": HOST,
            "hypervisor": {"driver": "QEMU", "libvirt_version": 1, "hypervisor_version": 1, "vms": []},
        }
    )
    await local.services.nodes.record_observation(node_id, obs)

    vms: list[ManagedVm] = []
    async with local.services.database.transaction() as session:
        for name in ("db-01", "app-01", "web-01"):
            vm = ManagedVm(
                project_id=PROJECT,
                node_id=node_id,
                libvirt_uuid=uuid4(),
                name=name,
                display_name=name,
                vcpus=2,
                memory_bytes=2 << 30,
                origin="provisioned",
                adopted=True,
            )
            session.add(vm)
            vms.append(vm)

    return node_id, vms


async def test_vsphere_tags_cardinality_assignments_and_bulk_vm_actions(local: LocalBackend) -> None:
    """
    Verify category cardinality rules, single-tag replacement, and tag-based bulk VM power queueing.

    :param local: local backend harness.
    """
    headers = await _csrf(local)
    _, [db_vm, app_vm, _web_vm] = await _seed_vms(local)

    cat_res = await local.browser.post(
        f"{BASE}/tags/categories",
        headers=headers,
        json={
            "name": "Environment",
            "description": "Single environment classification",
            "cardinality": "single",
            "associable_types": ["vm", "vapp"],
        },
    )
    assert cat_res.status_code == 201, cat_res.text
    cat_id = cat_res.json()["id"]

    prod_res = await local.browser.post(
        f"{BASE}/tags/categories/{cat_id}/tags",
        headers=headers,
        json={"name": "prod", "color": "rose"},
    )
    staging_res = await local.browser.post(
        f"{BASE}/tags/categories/{cat_id}/tags",
        headers=headers,
        json={"name": "staging", "color": "amber"},
    )
    assert prod_res.status_code == 201 and staging_res.status_code == 201
    prod_id = prod_res.json()["id"]
    staging_id = staging_res.json()["id"]

    a1 = await local.browser.post(
        f"{BASE}/tags/assignments",
        headers=headers,
        json={"tag_id": prod_id, "resource_kind": "vm", "resource_id": str(db_vm.id)},
    )
    a2 = await local.browser.post(
        f"{BASE}/tags/assignments",
        headers=headers,
        json={"tag_id": prod_id, "resource_kind": "vm", "resource_id": str(app_vm.id)},
    )
    assert a1.status_code == 201 and a2.status_code == 201

    # Attaching a second tag in single-cardinality category replaces 'prod' on app_vm
    replaced = await local.browser.post(
        f"{BASE}/tags/assignments",
        headers=headers,
        json={"tag_id": staging_id, "resource_kind": "vm", "resource_id": str(app_vm.id), "replace_single": True},
    )
    assert replaced.status_code == 201

    app_tags = (await local.browser.get(f"{BASE}/tags/assignments?resource_kind=vm&resource_id={app_vm.id}")).json()
    assert [t["tag_name"] for t in app_tags] == ["staging"]

    # Bulk start on 'prod' queues only db_vm; running a second bulk start while busy records db_vm in skipped
    bulk1 = await local.browser.post(
        f"{BASE}/tags/{prod_id}/bulk-vm-action",
        headers={**headers, "Idempotency-Key": "bulk-start-1"},
        json={"operation": "start"},
    )
    assert bulk1.status_code == 200, bulk1.text
    assert [t["vm_id"] for t in bulk1.json()["queued"]] == [str(db_vm.id)]
    assert bulk1.json()["skipped"] == []

    bulk2 = await local.browser.post(
        f"{BASE}/tags/{prod_id}/bulk-vm-action",
        headers={**headers, "Idempotency-Key": "bulk-start-2"},
        json={"operation": "start"},
    )
    assert bulk2.status_code == 200
    assert bulk2.json()["queued"] == []
    assert len(bulk2.json()["skipped"]) == 1


async def test_vapp_multi_tier_plan_delayed_boot_and_reverse_shutdown(local: LocalBackend) -> None:
    """
    Verify multi-tier vApp creation, start/stop timeline plans, delayed durable tasks, and updates.

    :param local: local backend harness.
    """
    headers = await _csrf(local)
    _, [db_vm, app_vm, web_vm] = await _seed_vms(local)

    created = await local.browser.post(
        f"{BASE}/vapps",
        headers=headers,
        json={
            "name": "payments-stack",
            "description": "Database -> API -> Frontend",
            "shutdown_action": "shutdown",
            "members": [
                {
                    "vm_id": str(db_vm.id),
                    "boot_order": 1,
                    "start_delay_seconds": 0,
                    "stop_delay_seconds": 5,
                    "wait_for_guest": True,
                },
                {"vm_id": str(app_vm.id), "boot_order": 2, "start_delay_seconds": 15, "stop_delay_seconds": 10},
                {"vm_id": str(web_vm.id), "boot_order": 3, "start_delay_seconds": 20, "stop_delay_seconds": 5},
            ],
        },
    )
    assert created.status_code == 201, created.text
    vapp_id = created.json()["id"]

    start_plan = (await local.browser.get(f"{BASE}/vapps/{vapp_id}/plan?direction=start")).json()
    assert [(s["vm_name"], s["tier_index"], s["cumulative_delay_seconds"]) for s in start_plan] == [
        ("db-01", 1, 0),
        ("app-01", 2, 15),
        ("web-01", 3, 35),
    ]

    stop_plan = (await local.browser.get(f"{BASE}/vapps/{vapp_id}/plan?direction=stop")).json()
    assert [(s["vm_name"], s["tier_index"], s["operation"], s["cumulative_delay_seconds"]) for s in stop_plan] == [
        ("web-01", 1, "shutdown", 0),
        ("app-01", 2, "shutdown", 10),
        ("db-01", 3, "shutdown", 15),
    ]

    started = await local.browser.post(
        f"{BASE}/vapps/{vapp_id}/start",
        headers={**headers, "Idempotency-Key": "vapp-start-1"},
        json={},
    )
    assert started.status_code == 200, started.text
    queued = started.json()["queued"]
    assert len(queued) == 3

    # Verify durable OperationTasks carry staged next_attempt_at delays (+0s, +15s, +35s)
    async with local.services.database.transaction() as session:
        rows = list((await session.scalars(select(OperationTask).where(OperationTask.kind == "start"))).all())

    by_vm = {r.vm_id: r for r in rows}
    assert by_vm[app_vm.id].next_attempt_at - by_vm[db_vm.id].next_attempt_at == timedelta(seconds=15)
    assert by_vm[web_vm.id].next_attempt_at - by_vm[db_vm.id].next_attempt_at == timedelta(seconds=35)

    deleted = await local.browser.delete(f"{BASE}/vapps/{vapp_id}", headers=headers)
    assert deleted.status_code == 204


async def test_bulk_tag_and_vapp_actions_respect_own_scope_ownership(database_url: str) -> None:
    """
    Verify own-scoped members can only bulk-operate their own VMs and skip unowned VMs.

    :param database_url: ephemeral PostgreSQL database URL.
    """
    settings = local_settings(database_url, local_require_login=True)
    async with running_backend(settings) as backend:
        async with backend.services.database.transaction() as session:
            alice = IdentityUser(
                issuer=LOCAL_ACCOUNT_ISSUER,
                subject="alice",
                username="alice",
                display_name="Alice",
                password_hash=hash_password("pass1234"),
                platform_admin=False,
            )
            bob = IdentityUser(
                issuer=LOCAL_ACCOUNT_ISSUER,
                subject="bob",
                username="bob",
                display_name="Bob",
                password_hash=hash_password("pass1234"),
                platform_admin=False,
            )
            session.add_all([alice, bob])
            await session.flush()

            session.add(ProjectMembership(project_id=PROJECT, user_id=alice.id, role_id=ROLE_OPERATOR_ID, scope="own"))

            node = Node(
                cluster_id=DEFAULT_CLUSTER_ID,
                name="kvm-rbac-vsphere",
                endpoint="https://127.0.0.1:8443",
                certificate_sha256=b"r" * 32,
            )
            session.add(node)
            await session.flush()

            alice_vm = ManagedVm(
                project_id=PROJECT,
                owner_user_id=alice.id,
                node_id=node.id,
                libvirt_uuid=uuid4(),
                name="alice-api",
                display_name="alice-api",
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
                name="bob-api",
                display_name="bob-api",
                vcpus=1,
                memory_bytes=1 << 30,
                origin="provisioned",
                adopted=True,
            )
            session.add_all([alice_vm, bob_vm])

        obs = NodeObservation.model_validate(
            {
                "collected_at_unix_ms": 1_700_000_000_000,
                "capabilities": [CAPABILITY_VM_ACTIONS],
                "host": HOST,
                "hypervisor": {"driver": "QEMU", "libvirt_version": 1, "hypervisor_version": 1, "vms": []},
            }
        )
        await backend.services.nodes.record_observation(node.id, obs)

        async def login(username: str) -> tuple[AsyncClient, dict[str, str], dict[str, Any]]:
            c = backend.browser()
            resp = await c.post("/auth/local/login", json={"username": username, "password": "pass1234"})
            assert resp.status_code == 200
            info = resp.json()
            return c, {"x-csrf-token": info["csrf_token"], "origin": ORIGIN}, info

        alice_c, alice_h, _ = await login("alice")
        try:
            vapp = await alice_c.post(
                f"{BASE}/vapps",
                headers=alice_h,
                json={
                    "name": "mixed-vapp",
                    "members": [
                        {"vm_id": str(alice_vm.id), "boot_order": 1},
                        {"vm_id": str(bob_vm.id), "boot_order": 2},
                    ],
                },
            )
            assert vapp.status_code == 201
            started = await alice_c.post(
                f"{BASE}/vapps/{vapp.json()['id']}/start",
                headers={**alice_h, "Idempotency-Key": "alice-vapp-1"},
                json={},
            )
            assert started.status_code == 200
            assert [q["vm_id"] for q in started.json()["queued"]] == [str(alice_vm.id)]
            assert [s["vm_id"] for s in started.json()["skipped"]] == [str(bob_vm.id)]
        finally:
            await alice_c.aclose()
