"""
Tests for per-user global/project quotas: domain helper, RBAC, CRUD API, and live enforcement.
"""

import time
from typing import Any
from uuid import UUID, uuid4

from compute_support import HOST, key
from harness import ORIGIN, Backend, local_settings, running_backend
from httpx import AsyncClient
from sqlalchemy import select

from virtbyte_backend.domain.compute import UserQuotaLimits, UserResourceUsage, over_user_quota
from virtbyte_backend.domain.role_defaults import ROLE_OPERATOR_ID, ROLE_PROJECT_ADMIN_ID
from virtbyte_backend.models import (
    DEFAULT_CLUSTER_ID,
    DEFAULT_PROJECT_ID,
    IdentityUser,
    ManagedVm,
    Network,
    NetworkPort,
    Node,
    ProjectMembership,
    StoragePool,
    VirtualDisk,
)
from virtbyte_backend.security.passwords import hash_password
from virtbyte_backend.services.identity import LOCAL_ACCOUNT_ISSUER
from virtbyte_contracts.agent import (
    CAPABILITY_BACKUP,
    CAPABILITY_CONFIGURE,
    CAPABILITY_ONLINE_OPS,
    CAPABILITY_PROVISIONING,
    CAPABILITY_SNAPSHOT,
    CAPABILITY_VM_ACTIONS,
)
from virtbyte_contracts.observation import NodeObservation, ObservedVm

GIB = 1 << 30
MIB = 1 << 20
PROJECT = DEFAULT_PROJECT_ID
BASE = f"/api/v1/projects/{PROJECT}"
ALL_CAPS = [
    CAPABILITY_VM_ACTIONS,
    CAPABILITY_CONFIGURE,
    CAPABILITY_PROVISIONING,
    CAPABILITY_ONLINE_OPS,
    CAPABILITY_SNAPSHOT,
    CAPABILITY_BACKUP,
]


async def _login(client: AsyncClient, username: str) -> dict[str, str]:
    """
    Sign in as ``username`` and return CSRF + Origin headers.

    :param client: browser HTTP client.
    :param username: seeded account username.
    """
    res = await client.post("/auth/local/login", json={"username": username, "password": "pass1234"})
    assert res.status_code == 200, res.text
    csrf = res.json()["csrf_token"] or ""
    return {"x-csrf-token": csrf, "origin": ORIGIN}


def test_over_user_quota_domain_rules() -> None:
    """
    Verify positive deltas enforce ceilings in order while unlimited/shrinking deltas pass.
    """
    unlimited = UserQuotaLimits()
    heavy = UserResourceUsage(
        vms=50,
        vcpus=128,
        memory_bytes=256 * GIB,
        disk_bytes=1024 * GIB,
        snapshot_bytes=200 * GIB,
        backup_bytes=500 * GIB,
    )
    assert over_user_quota(unlimited, heavy, UserResourceUsage(vms=1, vcpus=8, backup_bytes=50 * GIB)) is None

    limits = UserQuotaLimits(
        max_vms=2,
        max_vcpus=4,
        max_memory_bytes=4 * GIB,
        max_disk_bytes=40 * GIB,
        max_snapshot_bytes=10 * GIB,
        max_backup_bytes=20 * GIB,
    )
    used = UserResourceUsage(
        vms=2,
        vcpus=3,
        memory_bytes=3 * GIB,
        disk_bytes=35 * GIB,
        snapshot_bytes=8 * GIB,
        backup_bytes=18 * GIB,
    )

    assert over_user_quota(limits, used, UserResourceUsage(vms=1)) == "vms"
    assert over_user_quota(limits, used, UserResourceUsage(vcpus=2)) == "vcpus"
    assert over_user_quota(limits, used, UserResourceUsage(memory_bytes=2 * GIB)) == "memory"
    assert over_user_quota(limits, used, UserResourceUsage(disk_bytes=10 * GIB)) == "disk_space"
    assert over_user_quota(limits, used, UserResourceUsage(snapshot_bytes=5 * GIB)) == "snapshot_space"
    assert over_user_quota(limits, used, UserResourceUsage(backup_bytes=5 * GIB)) == "backup_space"

    # Shrinking must be permitted even when existing usage exceeds the configured cap.
    over_used = UserResourceUsage(vms=5, vcpus=8, memory_bytes=8 * GIB)
    assert over_user_quota(limits, over_used, UserResourceUsage(vcpus=-2, memory_bytes=-2 * GIB)) is None


async def test_user_quota_crud_and_rbac(database_url: str) -> None:
    """
    Verify admin/project-admin quota CRUD endpoints, self-service filtering, and RBAC checks.

    :param database_url: ephemeral SQLite database URL.
    """
    settings = local_settings(database_url, local_require_login=True)
    async with running_backend(settings) as backend:
        async with backend.services.database.transaction() as session:
            admin = IdentityUser(
                issuer=LOCAL_ACCOUNT_ISSUER,
                subject="admin",
                username="admin",
                display_name="Platform Admin",
                password_hash=hash_password("pass1234"),
                platform_admin=True,
            )
            alice = IdentityUser(
                issuer=LOCAL_ACCOUNT_ISSUER,
                subject="alice",
                username="alice",
                display_name="Alice Ops",
                password_hash=hash_password("pass1234"),
                platform_admin=False,
            )
            bob = IdentityUser(
                issuer=LOCAL_ACCOUNT_ISSUER,
                subject="bob",
                username="bob",
                display_name="Bob Ops",
                password_hash=hash_password("pass1234"),
                platform_admin=False,
            )
            carol = IdentityUser(
                issuer=LOCAL_ACCOUNT_ISSUER,
                subject="carol",
                username="carol",
                display_name="Carol Project Admin",
                password_hash=hash_password("pass1234"),
                platform_admin=False,
            )
            session.add_all([admin, alice, bob, carol])
            await session.flush()

            session.add_all(
                [
                    ProjectMembership(project_id=PROJECT, user_id=alice.id, role_id=ROLE_OPERATOR_ID, scope="own"),
                    ProjectMembership(project_id=PROJECT, user_id=bob.id, role_id=ROLE_OPERATOR_ID, scope="all"),
                    ProjectMembership(project_id=PROJECT, user_id=carol.id, role_id=ROLE_PROJECT_ADMIN_ID, scope="all"),
                ]
            )

        async with (
            backend.browser() as admin_c,
            backend.browser() as alice_c,
            backend.browser() as carol_c,
        ):
            admin_h = await _login(admin_c, "admin")
            alice_h = await _login(alice_c, "alice")
            carol_h = await _login(carol_c, "carol")

            # Platform admin sets global quota for Alice and project quota for Bob.
            put_global = await admin_c.put(
                f"/api/v1/identity/users/{alice.id}/quotas",
                headers=admin_h,
                json={"max_vms": 4, "max_vcpus": 8, "max_disk_bytes": 100 * GIB},
            )
            assert put_global.status_code == 200, put_global.text
            assert put_global.json()["project_id"] is None
            assert put_global.json()["max_vms"] == 4

            put_bob = await admin_c.put(
                f"{BASE}/user-quotas/{bob.id}",
                headers=admin_h,
                json={"max_vms": 2},
            )
            assert put_bob.status_code == 200, put_bob.text

            # Project admin (Carol) cannot manage global quotas, but can upsert/delete project overrides.
            assert (
                await carol_c.put(
                    f"/api/v1/identity/users/{alice.id}/quotas",
                    headers=carol_h,
                    json={"max_vms": 9},
                )
            ).status_code == 403

            put_alice_proj = await carol_c.put(
                f"{BASE}/user-quotas/{alice.id}",
                headers=carol_h,
                json={"max_vms": 2, "max_vcpus": 4},
            )
            assert put_alice_proj.status_code == 200, put_alice_proj.text

            # Alice sees her own global + project quotas, cannot inspect Bob's or mutate quotas.
            mine = await alice_c.get("/api/v1/profile/quotas")
            assert mine.status_code == 200
            mine_body = mine.json()
            assert mine_body["global_quota"]["max_vms"] == 4
            assert len(mine_body["project_quotas"]) == 1
            assert mine_body["project_quotas"][0]["max_vms"] == 2

            assert (await alice_c.get(f"/api/v1/identity/users/{alice.id}/quotas")).status_code == 200
            assert (await alice_c.get(f"/api/v1/identity/users/{bob.id}/quotas")).status_code == 403
            assert (
                await alice_c.put(f"{BASE}/user-quotas/{alice.id}", headers=alice_h, json={"max_vms": 99})
            ).status_code == 403

            # Non-admin project list filters to caller only; project-admin sees both Alice and Bob.
            alice_proj_list = (await alice_c.get(f"{BASE}/user-quotas")).json()
            assert [row["user_id"] for row in alice_proj_list] == [str(alice.id)]

            carol_proj_list = (await carol_c.get(f"{BASE}/user-quotas")).json()
            assert {row["user_id"] for row in carol_proj_list} == {str(alice.id), str(bob.id)}

            # Clean delete via project-admin and platform-admin routes.
            assert (await carol_c.delete(f"{BASE}/user-quotas/{alice.id}", headers=carol_h)).status_code == 204
            assert (
                await admin_c.delete(f"/api/v1/identity/users/{alice.id}/quotas", headers=admin_h)
            ).status_code == 204


async def _seed_enforcement_world(backend: Backend) -> dict[str, Any]:
    """
    Create Alice, Admin, an active node/pool/network, one owned running VM, and one unadopted guest.

    :param backend: running local backend.
    """
    unadopted_uuid = uuid4()
    pool_uuid = uuid4()
    net_uuid = uuid4()
    node_id = uuid4()

    async with backend.services.database.transaction() as session:
        admin = IdentityUser(
            issuer=LOCAL_ACCOUNT_ISSUER,
            subject="admin",
            username="admin",
            display_name="Platform Admin",
            password_hash=hash_password("pass1234"),
            platform_admin=True,
        )
        alice = IdentityUser(
            issuer=LOCAL_ACCOUNT_ISSUER,
            subject="alice",
            username="alice",
            display_name="Alice Ops",
            password_hash=hash_password("pass1234"),
            platform_admin=False,
        )
        session.add_all([admin, alice])
        await session.flush()

        session.add(
            ProjectMembership(
                project_id=PROJECT,
                user_id=alice.id,
                role_id=ROLE_OPERATOR_ID,
                scope="own",
                permissions=["vm.configure"],
            )
        )
        node = Node(
            id=node_id,
            cluster_id=DEFAULT_CLUSTER_ID,
            name="kvm-quota-1",
            endpoint="https://127.0.0.1:9444",
            certificate_sha256=b"q" * 32,
        )
        session.add(node)
        await session.flush()

    obs_running = NodeObservation.model_validate(
        {
            "collected_at_unix_ms": int(time.time() * 1000),
            "capabilities": ALL_CAPS,
            "host": HOST | {"logical_cpus": 16, "memory_total_bytes": 64 * GIB, "memory_available_bytes": 32 * GIB},
            "hypervisor": {
                "kvm_supported": True,
                "driver": "QEMU",
                "libvirt_version": 1,
                "hypervisor_version": 1,
                "vms": [
                    {"uuid": str(unadopted_uuid), "name": "stray", "state": "stopped", "vcpus": 2, "memory_bytes": GIB},
                ],
                "storage_pools": [
                    {
                        "uuid": str(pool_uuid),
                        "name": "images",
                        "type": "dir",
                        "state": "running",
                        "capacity_bytes": 500 * GIB,
                        "allocation_bytes": 0,
                        "available_bytes": 400 * GIB,
                    }
                ],
                "networks": [{"uuid": str(net_uuid), "name": "lan", "active": True}],
            },
        }
    )
    await backend.services.nodes.record_observation(node_id, obs_running)

    async with backend.services.database.transaction() as session:
        pool_id = (await session.scalars(select(StoragePool.id).where(StoragePool.node_id == node_id))).one()
        network_id = (await session.scalars(select(Network.id).where(Network.node_id == node_id))).one()
        vm_uuid = uuid4()
        alice_vm = ManagedVm(
            project_id=PROJECT,
            owner_user_id=alice.id,
            node_id=node_id,
            libvirt_uuid=vm_uuid,
            name="alice-app",
            vcpus=2,
            memory_bytes=2 * GIB,
            origin="provisioned",
            adopted=True,
        )
        session.add(alice_vm)
        await session.flush()

        root_disk = VirtualDisk(
            project_id=PROJECT,
            owner_user_id=alice.id,
            vm_id=alice_vm.id,
            origin_vm_id=alice_vm.id,
            pool_id=pool_id,
            volume_name=f"virtbyte-{alice_vm.id}-root.qcow2",
            capacity_bytes=20 * GIB,
            state="READY",
        )
        port = NetworkPort(
            project_id=PROJECT,
            owner_user_id=alice.id,
            vm_id=alice_vm.id,
            network_id=network_id,
            slot=0,
            mac="52:54:00:aa:bb:cc",
        )
        session.add_all([root_disk, port])

    async def report_state(vm_state: str) -> None:
        assert obs_running.hypervisor is not None
        vms = [
            ObservedVm.model_validate(
                {"uuid": str(unadopted_uuid), "name": "stray", "state": "stopped", "vcpus": 2, "memory_bytes": GIB}
            ),
            ObservedVm.model_validate(
                {"uuid": str(vm_uuid), "name": "alice-app", "state": vm_state, "vcpus": 2, "memory_bytes": 2 * GIB}
            ),
        ]
        obs = obs_running.model_copy(
            update={
                "collected_at_unix_ms": int(time.time() * 1000),
                "hypervisor": obs_running.hypervisor.model_copy(update={"vms": vms}),
            }
        )
        await backend.services.nodes.record_observation(node_id, obs)

    await report_state("running")
    return {
        "admin_id": admin.id,
        "alice_id": alice.id,
        "node_id": node_id,
        "pool_id": pool_id,
        "network_id": network_id,
        "vm_id": alice_vm.id,
        "disk_id": root_disk.id,
        "unadopted_uuid": unadopted_uuid,
        "report_state": report_state,
    }


async def test_user_quotas_enforced_across_vm_disk_snapshot_and_backup_ops(database_url: str) -> None:
    """
    Verify user quota enforcement across provision, adopt, clone, hot-plug, disk resize, snapshot and backup.

    :param database_url: ephemeral SQLite database URL.
    """
    settings = local_settings(database_url, local_require_login=True)
    async with running_backend(settings) as backend:
        world = await _seed_enforcement_world(backend)
        admin_id: UUID = world["admin_id"]
        alice_id: UUID = world["alice_id"]
        vm_id: UUID = world["vm_id"]
        disk_id: UUID = world["disk_id"]

        async with backend.browser() as admin_c, backend.browser() as alice_c:
            admin_h = await _login(admin_c, "admin")
            alice_h = await _login(alice_c, "alice")

            async def set_alice_quota(**limits: Any) -> None:
                res = await admin_c.put(
                    f"/api/v1/identity/users/{alice_id}/quotas",
                    headers=admin_h,
                    json=limits,
                )
                assert res.status_code == 200, res.text

            # 1. VM ceiling blocks adopt (for admin) & provision (for Alice).
            res_admin_q = await admin_c.put(
                f"/api/v1/identity/users/{admin_id}/quotas",
                headers=admin_h,
                json={"max_vms": 0},
            )
            assert res_admin_q.status_code == 200
            adopt_res = await admin_c.post(
                f"{BASE}/vms",
                headers={**admin_h, **key()},
                json={"node_id": str(world["node_id"]), "libvirt_uuid": str(world["unadopted_uuid"])},
            )
            assert adopt_res.status_code == 409
            assert "user quota exceeded: vms" in adopt_res.json()["detail"]

            await set_alice_quota(max_vms=1)

            prov_body = {
                "name": "alice-second",
                "vcpus": 2,
                "memory_mib": 2048,
                "disk_gib": 10,
                "storage_pool_id": str(world["pool_id"]),
                "network_id": str(world["network_id"]),
            }
            prov_vm = await alice_c.post(f"{BASE}/provision", headers={**alice_h, **key()}, json=prov_body)
            assert prov_vm.status_code == 409
            assert "user quota exceeded: vms" in prov_vm.json()["detail"]

            # 2. vCPU & memory ceilings block provision and hot-plug upsizing, but allow downsizing.
            await set_alice_quota(max_vms=3, max_vcpus=3, max_memory_bytes=8 * GIB)
            prov_cpu = await alice_c.post(f"{BASE}/provision", headers={**alice_h, **key()}, json=prov_body)
            assert prov_cpu.status_code == 409
            assert "user quota exceeded: vcpus" in prov_cpu.json()["detail"]

            await set_alice_quota(max_vms=3, max_vcpus=8, max_memory_bytes=3 * GIB)
            prov_mem = await alice_c.post(f"{BASE}/provision", headers={**alice_h, **key()}, json=prov_body)
            assert prov_mem.status_code == 409
            assert "user quota exceeded: memory" in prov_mem.json()["detail"]

            # Hot-plug up fails on vcpus (note: generation stays 1 since it was rejected).
            await set_alice_quota(max_vms=3, max_vcpus=1, max_memory_bytes=2 * GIB)
            hp_up = await alice_c.post(
                f"{BASE}/vms/{vm_id}/hot-plug/cpu-memory",
                headers={**alice_h, **key()},
                json={"vcpus": 4, "expected_generation": 1},
            )
            assert hp_up.status_code == 409
            assert "user quota exceeded: vcpus" in hp_up.json()["detail"]

            # 3. Disk ceiling blocks clone, disk attach, and disk resize.
            await set_alice_quota(max_vms=5, max_vcpus=10, max_memory_bytes=16 * GIB, max_disk_bytes=25 * GIB)
            clone_res = await alice_c.post(
                f"{BASE}/vms/{vm_id}/clone",
                headers={**alice_h, **key()},
                json={"name": "alice-clone", "linked": False, "expected_generation": 1},
            )
            assert clone_res.status_code == 409
            assert "user quota exceeded: disk_space" in clone_res.json()["detail"]

            attach_res = await alice_c.post(
                f"{BASE}/vms/{vm_id}/hot-plug/disks/attach",
                headers={**alice_h, **key()},
                json={"size_gib": 10, "expected_generation": 1},
            )
            assert attach_res.status_code == 409
            assert "user quota exceeded: disk_space" in attach_res.json()["detail"]

            await world["report_state"]("stopped")
            resize_res = await alice_c.post(
                f"{BASE}/vms/{vm_id}/disks/resize",
                headers={**alice_h, **key()},
                json={"disk_id": str(disk_id), "new_capacity_gib": 30, "expected_generation": 1},
            )
            assert resize_res.status_code == 409
            assert "user quota exceeded: disk_space" in resize_res.json()["detail"]

            # 4. Snapshot and backup byte ceilings block creation.
            await set_alice_quota(max_snapshot_bytes=256 * MIB, max_backup_bytes=1024)
            snap_res = await alice_c.post(
                f"{BASE}/vms/{vm_id}/snapshots",
                headers={**alice_h, **key()},
                json={"name": "snap-over", "expected_generation": 1},
            )
            assert snap_res.status_code == 409
            assert "user quota exceeded: snapshot_space" in snap_res.json()["detail"]

            backup_res = await alice_c.post(
                f"{BASE}/vms/{vm_id}/backups",
                headers={**alice_h, **key()},
                json={"name": "backup-over", "expected_generation": 1},
            )
            assert backup_res.status_code == 409
            assert "user quota exceeded: backup_space" in backup_res.json()["detail"]

            # 5. Downsizing even with tight vCPU cap (max_vcpus=1 < current 2) is allowed!
            await world["report_state"]("running")
            await set_alice_quota(max_vms=3, max_vcpus=1, max_memory_bytes=2 * GIB)
            hp_down = await alice_c.post(
                f"{BASE}/vms/{vm_id}/hot-plug/cpu-memory",
                headers={**alice_h, **key()},
                json={"vcpus": 1, "memory_mib": 1024, "expected_generation": 1},
            )
            assert hp_down.status_code == 202, hp_down.text
