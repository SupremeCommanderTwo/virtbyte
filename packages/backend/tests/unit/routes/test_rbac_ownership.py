"""
Tests for scoped RBAC (all vs own), resource ownership stamping, owner self-service,
object ACL sharing/revocation, and cascading ownership transfer.
"""

from typing import Any
from uuid import uuid4

from harness import ORIGIN, local_settings, running_backend
from httpx import AsyncClient

from virtbyte_backend.domain.clock import utc_now
from virtbyte_backend.domain.enterprise import MembershipAccess, ObjectAcl, evaluate_object_access
from virtbyte_backend.domain.identity_inputs import MembershipAssignment
from virtbyte_backend.domain.permissions import (
    OPERATOR_PROJECT_PERMISSIONS,
    OWNER_OPERATOR_PERMISSIONS,
    VIEWER_PROJECT_PERMISSIONS,
)
from virtbyte_backend.domain.principals import Permission, Principal, ResourceScope
from virtbyte_backend.domain.role_defaults import ROLE_OPERATOR_ID, ROLE_VIEWER_ID
from virtbyte_backend.models import (
    DEFAULT_PROJECT_ID,
    Cluster,
    IdentityUser,
    ManagedVm,
    Node,
    StoragePool,
    VirtualDisk,
    VirtualNetwork,
)
from virtbyte_backend.security.passwords import hash_password
from virtbyte_backend.services.identity import LOCAL_ACCOUNT_ISSUER

PROJECT = DEFAULT_PROJECT_ID
BASE = f"/api/v1/projects/{PROJECT}"


def test_evaluate_object_access_respects_scope_ownership_and_acls() -> None:
    """
    Verify evaluate_object_access enforces visibility scope, ownership, and object ACLs.
    """
    assert not evaluate_object_access(
        "vm.view",
        MembershipAccess(
            is_platform_admin=False, permissions=OPERATOR_PROJECT_PERMISSIONS, is_owner=False, resource_scope="own"
        ),
        ObjectAcl([], []),
    )

    assert evaluate_object_access(
        "vm.configure",
        MembershipAccess(
            is_platform_admin=False, permissions=OWNER_OPERATOR_PERMISSIONS, is_owner=True, resource_scope="own"
        ),
        ObjectAcl([], []),
    )
    assert evaluate_object_access(
        "vm.delete",
        MembershipAccess(
            is_platform_admin=False, permissions=OWNER_OPERATOR_PERMISSIONS, is_owner=True, resource_scope="own"
        ),
        ObjectAcl([], []),
    )

    assert evaluate_object_access(
        "vm.operate",
        MembershipAccess(
            is_platform_admin=False, permissions=OPERATOR_PROJECT_PERMISSIONS, is_owner=False, resource_scope="all"
        ),
        ObjectAcl([], []),
    )
    assert not evaluate_object_access(
        "vm.delete",
        MembershipAccess(
            is_platform_admin=False, permissions=OPERATOR_PROJECT_PERMISSIONS, is_owner=False, resource_scope="all"
        ),
        ObjectAcl([], []),
    )

    assert evaluate_object_access(
        "vm.operate",
        MembershipAccess(
            is_platform_admin=False, permissions=OPERATOR_PROJECT_PERMISSIONS, is_owner=False, resource_scope="own"
        ),
        ObjectAcl([], ["vm.view", "vm.operate"]),
    )

    scoped_viewer = Principal(
        user_id=uuid4(),
        display_name="Scoped",
        platform_admin=False,
        permissions={PROJECT: frozenset(VIEWER_PROJECT_PERMISSIONS) | frozenset({"network.manage"})},
        scopes={PROJECT: ResourceScope.OWN},
        role_ids={PROJECT: ROLE_VIEWER_ID},
    )
    assert scoped_viewer.is_scoped_to_own(PROJECT) is True
    assert scoped_viewer.can(PROJECT, Permission.OPERATE) is True
    assert scoped_viewer.has_project_capability(PROJECT, "network.manage") is True
    assert scoped_viewer.has_project_capability(PROJECT, "vm.delete") is False


async def test_scoped_rbac_ownership_acl_sharing_and_transfer(database_url: str) -> None:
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
                display_name="Alice Dev",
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
            charlie = IdentityUser(
                issuer=LOCAL_ACCOUNT_ISSUER,
                subject="charlie",
                username="charlie",
                display_name="Charlie Lead",
                password_hash=hash_password("pass1234"),
                platform_admin=False,
            )
            session.add_all([admin, alice, bob, charlie])
            await session.flush()

            cluster = Cluster(name="main")
            session.add(cluster)
            await session.flush()
            node = Node(
                cluster_id=cluster.id,
                name="node-1",
                endpoint="https://127.0.0.1:9443",
                certificate_sha256=b"\x00" * 32,
            )
            session.add(node)
            await session.flush()

            pool = StoragePool(
                node_id=node.id,
                pool_uuid=uuid4(),
                name="local-pool",
                type="dir",
                state="running",
                capacity_bytes=500 << 30,
                available_bytes=400 << 30,
                allocation_bytes=0,
                first_seen_at=utc_now(),
            )
            session.add(pool)
            await session.flush()

            vnet = VirtualNetwork(
                cluster_id=cluster.id,
                node_id=node.id,
                name="br-dev",
                cidr="10.90.0.0/24",
                gateway_ip="10.90.0.1",
            )
            session.add(vnet)
            await session.flush()

            alice_vm = ManagedVm(
                project_id=PROJECT,
                owner_user_id=alice.id,
                node_id=node.id,
                libvirt_uuid=uuid4(),
                name="alice-vm-01",
                vcpus=2,
                memory_bytes=2 << 30,
                origin="provisioned",
                adopted=True,
            )
            bob_vm = ManagedVm(
                project_id=PROJECT,
                owner_user_id=bob.id,
                node_id=node.id,
                libvirt_uuid=uuid4(),
                name="bob-vm-01",
                vcpus=2,
                memory_bytes=2 << 30,
                origin="provisioned",
                adopted=True,
            )
            session.add_all([alice_vm, bob_vm])
            await session.flush()

            alice_disk = VirtualDisk(
                project_id=PROJECT,
                owner_user_id=alice.id,
                vm_id=alice_vm.id,
                origin_vm_id=alice_vm.id,
                pool_id=pool.id,
                volume_name=f"virtbyte-{alice_vm.id}-root.qcow2",
                capacity_bytes=20 << 30,
                state="READY",
            )
            bob_disk = VirtualDisk(
                project_id=PROJECT,
                owner_user_id=bob.id,
                vm_id=bob_vm.id,
                origin_vm_id=bob_vm.id,
                pool_id=pool.id,
                volume_name=f"virtbyte-{bob_vm.id}-root.qcow2",
                capacity_bytes=20 << 30,
                state="READY",
            )
            session.add_all([alice_disk, bob_disk])

        await backend.services.identity.set_member(
            alice.id,
            PROJECT,
            MembershipAssignment(
                ROLE_OPERATOR_ID,
                scope="own",
                permissions=["vm.configure", "vm.delete", "vm.force_stop", "acl.share", "ownership.transfer"],
            ),
            actor="test",
        )
        await backend.services.identity.set_member(
            bob.id, PROJECT, MembershipAssignment(ROLE_OPERATOR_ID, scope="own"), actor="test"
        )
        await backend.services.identity.set_member(
            charlie.id, PROJECT, MembershipAssignment(ROLE_OPERATOR_ID, scope="all"), actor="test"
        )

        async def sign_in(username: str) -> tuple[AsyncClient, dict[str, str], dict[str, Any]]:
            browser = backend.browser()
            resp = await browser.post("/auth/local/login", json={"username": username, "password": "pass1234"})
            assert resp.status_code == 200
            info = resp.json()
            headers = {"x-csrf-token": info["csrf_token"], "origin": ORIGIN}
            return browser, headers, info

        admin_b, admin_h, _ = await sign_in("admin")
        alice_b, alice_h, alice_info = await sign_in("alice")
        bob_b, bob_h, _ = await sign_in("bob")
        charlie_b, charlie_h, _ = await sign_in("charlie")

        try:
            assert len(alice_info["project_roles"]) == 1
            assert alice_info["project_roles"][0]["project_id"] == str(PROJECT)
            assert alice_info["project_roles"][0]["role_id"] == str(ROLE_OPERATOR_ID)
            assert alice_info["project_roles"][0]["role_name"] == "Operator"
            assert alice_info["project_roles"][0]["scope"] == "own"

            # 1) Own-scoped Alice sees only Alice's VM & disk, while All-scoped Charlie sees both
            alice_vms = (await alice_b.get(f"{BASE}/vms")).json()["items"]
            assert [v["id"] for v in alice_vms] == [str(alice_vm.id)]
            assert alice_vms[0]["owner_user_id"] == str(alice.id)
            assert alice_vms[0]["owner_display_name"] == "Alice Dev"

            charlie_vms = (await charlie_b.get(f"{BASE}/vms")).json()["items"]
            assert {v["id"] for v in charlie_vms} == {str(alice_vm.id), str(bob_vm.id)}

            alice_disks = (await alice_b.get(f"{BASE}/disks")).json()["items"]
            assert [d["id"] for d in alice_disks] == [str(alice_disk.id)]
            assert alice_disks[0]["owner_display_name"] == "Alice Dev"

            # 2) Networking resources created by Alice/Bob stamp owner and isolate in own scope
            alice_ip_resp = await alice_b.post(
                f"{BASE}/ip-allocations",
                json={"virtual_network_id": str(vnet.id), "vm_id": str(alice_vm.id)},
                headers=alice_h,
            )
            assert alice_ip_resp.status_code == 201
            assert alice_ip_resp.json()["owner_user_id"] == str(alice.id)
            assert alice_ip_resp.json()["owner_display_name"] == "Alice Dev"
            alice_ip_id = alice_ip_resp.json()["id"]

            bob_sg_resp = await bob_b.post(
                f"{BASE}/security-groups",
                json={
                    "name": "bob-sg",
                    "description": "SSH only",
                    "rules": [
                        {"direction": "in", "action": "accept", "protocol": "tcp", "port_start": 22, "port_end": 22}
                    ],
                },
                headers=bob_h,
            )
            assert bob_sg_resp.status_code == 201
            assert bob_sg_resp.json()["owner_user_id"] == str(bob.id)
            bob_sg_id = bob_sg_resp.json()["id"]

            assert [ip["id"] for ip in (await alice_b.get(f"{BASE}/ip-allocations")).json()] == [alice_ip_id]
            assert (await bob_b.get(f"{BASE}/ip-allocations")).json() == []
            assert (await alice_b.get(f"{BASE}/security-groups")).json() == []

            # Alice cannot delete Bob's security group, view Bob's VM, or act on Bob's VM
            assert (await alice_b.delete(f"{BASE}/security-groups/{bob_sg_id}", headers=alice_h)).status_code == 403
            assert (await alice_b.get(f"{BASE}/vms/{bob_vm.id}")).status_code == 403
            assert (
                await alice_b.post(
                    f"{BASE}/vms/{bob_vm.id}/actions",
                    json={"operation": "start", "expected_generation": 1},
                    headers={**alice_h, "Idempotency-Key": "act-denied-1"},
                )
            ).status_code == 403

            # 3) Owner self-service: Alice can rename her OWN VM; non-owner Charlie (scope="all") cannot
            renamed = await alice_b.post(
                f"{BASE}/vms/{alice_vm.id}/rename",
                json={"display_name": "alice-web", "expected_generation": 1},
                headers=alice_h,
            )
            assert renamed.status_code == 200
            assert renamed.json()["display_name"] == "alice-web"

            charlie_rename = await charlie_b.post(
                f"{BASE}/vms/{alice_vm.id}/rename",
                json={"display_name": "hijack", "expected_generation": 1},
                headers=charlie_h,
            )
            assert charlie_rename.status_code == 403

            # 4) Alice shares her VM with Bob via Object ACL; Bob gains view+operate, still blocked on delete
            acl_grant = await alice_b.post(
                f"{BASE}/acl",
                json={
                    "subject_user_id": str(bob.id),
                    "resource_kind": "vm",
                    "resource_id": str(alice_vm.id),
                    "permissions": ["vm.view", "vm.operate"],
                },
                headers=alice_h,
            )
            assert acl_grant.status_code == 201
            acl_id = acl_grant.json()["id"]

            assert {v["id"] for v in (await bob_b.get(f"{BASE}/vms")).json()["items"]} == {
                str(alice_vm.id),
                str(bob_vm.id),
            }
            assert (await bob_b.get(f"{BASE}/vms/{alice_vm.id}")).status_code == 200
            assert (
                await bob_b.post(
                    f"{BASE}/vms/{alice_vm.id}/delete",
                    json={"expected_generation": 1, "confirmation_name": "alice-vm-01", "disks": "retain"},
                    headers={**bob_h, "Idempotency-Key": "del-denied-1"},
                )
            ).status_code == 403

            # Alice revokes Bob's ACL -> Bob immediately loses access
            assert (await alice_b.delete(f"{BASE}/acl/{acl_id}", headers=alice_h)).status_code == 204
            assert (await bob_b.get(f"{BASE}/vms/{alice_vm.id}")).status_code == 403

            # 5) Ownership transfer cascades from VM to disk & IP allocation
            transfer = await alice_b.post(
                f"{BASE}/ownership",
                json={"resource_kind": "vm", "resource_id": str(alice_vm.id), "owner_user_id": str(bob.id)},
                headers=alice_h,
            )
            assert transfer.status_code == 200
            assert transfer.json()["owner_user_id"] == str(bob.id)
            assert transfer.json()["owner_display_name"] == "Bob Ops"

            assert (await alice_b.get(f"{BASE}/vms")).json()["items"] == []
            assert (await alice_b.get(f"{BASE}/disks")).json()["items"] == []
            assert {v["id"] for v in (await bob_b.get(f"{BASE}/vms")).json()["items"]} == {
                str(alice_vm.id),
                str(bob_vm.id),
            }
            assert {d["id"] for d in (await bob_b.get(f"{BASE}/disks")).json()["items"]} == {
                str(alice_disk.id),
                str(bob_disk.id),
            }
            assert [ip["id"] for ip in (await bob_b.get(f"{BASE}/ip-allocations")).json()] == [alice_ip_id]

            # 6) Project members listing & updating Alice from own -> all
            members = (await admin_b.get(f"/api/v1/projects/{PROJECT}/members")).json()
            assert {m["username"] for m in members} == {"alice", "bob", "charlie"}

            promoted_scope = await admin_b.put(
                f"/api/v1/projects/{PROJECT}/members/{alice.id}",
                json={"role_id": str(ROLE_OPERATOR_ID), "scope": "all"},
                headers=admin_h,
            )
            assert promoted_scope.status_code == 200
            assert promoted_scope.json()["scope"] == "all"

            # Re-authenticate Alice so Principal reflects new scope="all"
            await alice_b.aclose()
            alice_b2, _, _ = await sign_in("alice")
            try:
                assert {v["id"] for v in (await alice_b2.get(f"{BASE}/vms")).json()["items"]} == {
                    str(alice_vm.id),
                    str(bob_vm.id),
                }
            finally:
                await alice_b2.aclose()
        finally:
            await admin_b.aclose()
            await alice_b.aclose()
            await bob_b.aclose()
            await charlie_b.aclose()
