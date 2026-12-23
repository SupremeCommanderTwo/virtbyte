"""
Tests for the expanded 35-permission RBAC catalog, custom role editing, direct user permissions,
and granular route enforcement.
"""

from uuid import uuid4

from harness import ORIGIN, local_settings, running_backend
from httpx import AsyncClient

from virtbyte_backend.domain.enterprise import MembershipAccess, ObjectAcl, evaluate_object_access
from virtbyte_backend.domain.identity_inputs import MembershipAssignment
from virtbyte_backend.domain.permissions import (
    OPERATOR_PROJECT_PERMISSIONS,
    OWNER_OPERATOR_PERMISSIONS,
    PERMISSION_CATALOG,
    PERMISSION_DESCRIPTORS,
    VIEWER_PROJECT_PERMISSIONS,
)
from virtbyte_backend.domain.role_defaults import ROLE_OPERATOR_ID, ROLE_PRESETS, ROLE_VIEWER_ID
from virtbyte_backend.models import DEFAULT_PROJECT_ID, Cluster, IdentityUser, ManagedVm, Node
from virtbyte_backend.security.passwords import hash_password
from virtbyte_backend.services.identity import LOCAL_ACCOUNT_ISSUER

PROJECT = DEFAULT_PROJECT_ID
BASE = f"/api/v1/projects/{PROJECT}"


def test_permission_catalog_and_role_presets_domain() -> None:
    """
    Verify all 35 granular permissions, categories, presets, and owner vs non-owner differentiation.
    """
    assert len(PERMISSION_CATALOG) == 35
    assert len(PERMISSION_DESCRIPTORS) == 35
    categories = {item.category for item in PERMISSION_DESCRIPTORS}
    assert categories == {
        "Compute",
        "Storage & Media",
        "Networking",
        "Access & Governance",
        "Monitoring & Automation",
        "Platform & Tenancy",
    }

    for preset in ROLE_PRESETS:
        assert set(preset.permissions).issubset(PERMISSION_CATALOG)
    assert VIEWER_PROJECT_PERMISSIONS.issubset(PERMISSION_CATALOG)
    assert OWNER_OPERATOR_PERMISSIONS.issubset(PERMISSION_CATALOG)

    assert evaluate_object_access(
        "vm.console",
        MembershipAccess(
            is_platform_admin=False, permissions=OPERATOR_PROJECT_PERMISSIONS, is_owner=False, resource_scope="all"
        ),
        ObjectAcl([], []),
    )
    assert evaluate_object_access(
        "security_group.manage",
        MembershipAccess(
            is_platform_admin=False, permissions=OPERATOR_PROJECT_PERMISSIONS, is_owner=False, resource_scope="all"
        ),
        ObjectAcl([], []),
    )
    for owner_only in ("vm.force_stop", "vm.configure", "vm.guest_agent", "acl.share", "ownership.transfer"):
        assert not evaluate_object_access(
            owner_only,
            MembershipAccess(
                is_platform_admin=False, permissions=OPERATOR_PROJECT_PERMISSIONS, is_owner=False, resource_scope="all"
            ),
            ObjectAcl([], []),
        )
        assert evaluate_object_access(
            owner_only,
            MembershipAccess(
                is_platform_admin=False, permissions=OWNER_OPERATOR_PERMISSIONS, is_owner=True, resource_scope="own"
            ),
            ObjectAcl([], []),
        )


async def test_granular_permission_catalog_api_and_route_enforcement(database_url: str) -> None:
    """
    Verify GET /api/v1/identity/permissions and route enforcement of granular permissions.

    :param database_url: ephemeral PostgreSQL database URL from fixture.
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
                display_name="Alice Custom",
                password_hash=hash_password("pass1234"),
                platform_admin=False,
            )
            bob = IdentityUser(
                issuer=LOCAL_ACCOUNT_ISSUER,
                subject="bob",
                username="bob",
                display_name="Bob Operator",
                password_hash=hash_password("pass1234"),
                platform_admin=False,
            )
            session.add_all([admin, alice, bob])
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
            session.add(alice_vm)

        await backend.services.identity.set_member(
            alice.id, PROJECT, MembershipAssignment(ROLE_VIEWER_ID, scope="own"), actor="test"
        )
        await backend.services.identity.set_member(
            bob.id, PROJECT, MembershipAssignment(ROLE_OPERATOR_ID, scope="all"), actor="test"
        )

        async def sign_in(username: str) -> tuple[AsyncClient, dict[str, str]]:
            browser = backend.browser()
            resp = await browser.post("/auth/local/login", json={"username": username, "password": "pass1234"})
            assert resp.status_code == 200
            headers = {"x-csrf-token": resp.json()["csrf_token"], "origin": ORIGIN}
            return browser, headers

        admin_b, admin_h = await sign_in("admin")
        bob_b, bob_h = await sign_in("bob")

        try:
            # 1) Permission catalog endpoint returns all 35 permissions and presets
            catalog_resp = await admin_b.get("/api/v1/identity/permissions")
            assert catalog_resp.status_code == 200
            catalog = catalog_resp.json()
            assert len(catalog["permissions"]) == 35
            assert len(catalog["presets"]) >= 5

            # 2) Create a granular custom role and assign it to Alice
            role_resp = await admin_b.post(
                "/api/v1/identity/roles",
                json={
                    "name": "Granular Ops",
                    "description": "Security groups, automation, force-stop and governance",
                    "permissions": [
                        "vm.view",
                        "vm.console",
                        "security_group.manage",
                        "automation.manage",
                    ],
                },
                headers=admin_h,
            )
            assert role_resp.status_code == 201
            role_body = role_resp.json()
            assert len(role_body["available_catalog"]) == 35

            attach = await admin_b.put(
                f"/api/v1/projects/{PROJECT}/members/{alice.id}",
                json={"role_id": role_body["id"], "scope": "own", "permissions": []},
                headers=admin_h,
            )
            assert attach.status_code == 200

            alice_b, alice_h = await sign_in("alice")
            try:
                # Granted granular capabilities succeed
                sg_ok = await alice_b.post(
                    f"{BASE}/security-groups",
                    json={
                        "name": "alice-sg",
                        "rules": [
                            {
                                "direction": "in",
                                "action": "accept",
                                "protocol": "tcp",
                                "port_start": 22,
                                "port_end": 22,
                            }
                        ],
                    },
                    headers=alice_h,
                )
                assert sg_ok.status_code == 201

                sched_ok = await alice_b.post(
                    f"/api/v1/automation/projects/{PROJECT}/schedules",
                    json={"name": "alice-cron", "action": "sample_usage", "cron_expr": "0 3 * * *", "payload": {}},
                    headers=alice_h,
                )
                assert sched_ok.status_code == 201

                # Ungranted granular capabilities return 403
                force_denied = await alice_b.post(
                    f"{BASE}/vms/{alice_vm.id}/force-stop",
                    json={"expected_generation": 1, "reason": "no permission"},
                    headers={**alice_h, "Idempotency-Key": str(uuid4())},
                )
                assert force_denied.status_code == 403

                # All-scope operator Bob can manage security groups, not force-stop or schedules
                bob_sg = await bob_b.post(
                    f"{BASE}/security-groups",
                    json={
                        "name": "bob-sg",
                        "rules": [
                            {
                                "direction": "in",
                                "action": "accept",
                                "protocol": "tcp",
                                "port_start": 80,
                                "port_end": 80,
                            }
                        ],
                    },
                    headers=bob_h,
                )
                assert bob_sg.status_code == 201

                bob_force = await bob_b.post(
                    f"{BASE}/vms/{alice_vm.id}/force-stop",
                    json={"expected_generation": 1, "reason": "not owner"},
                    headers={**bob_h, "Idempotency-Key": str(uuid4())},
                )
                assert bob_force.status_code == 403

                bob_sched = await bob_b.post(
                    f"/api/v1/automation/projects/{PROJECT}/schedules",
                    json={"name": "bob-cron", "action": "sample_usage", "cron_expr": "0 4 * * *", "payload": {}},
                    headers=bob_h,
                )
                assert bob_sched.status_code == 403
            finally:
                await alice_b.aclose()

            # 3) Edit custom role permissions via PUT /api/v1/identity/roles/{role_id}
            role_update = await admin_b.put(
                f"/api/v1/identity/roles/{role_body['id']}",
                json={
                    "name": "Granular Ops Plus",
                    "description": "Includes force-stop",
                    "permissions": ["vm.view", "vm.force_stop"],
                },
                headers=admin_h,
            )
            assert role_update.status_code == 200
            assert role_update.json()["name"] == "Granular Ops Plus"
            assert role_update.json()["permissions"] == ["vm.force_stop", "vm.view"]

            # 4) Assign direct user permissions without a role (role_id=None)
            direct_only = await admin_b.put(
                f"/api/v1/projects/{PROJECT}/members/{alice.id}",
                json={"role_id": None, "scope": "own", "permissions": ["vm.view", "vm.force_stop"]},
                headers=admin_h,
            )
            assert direct_only.status_code == 200
            direct_body = direct_only.json()
            assert direct_body["role_id"] is None
            assert direct_body["role_name"] is None
            assert direct_body["permissions"] == ["vm.force_stop", "vm.view"]
            assert direct_body["effective_permissions"] == ["vm.force_stop", "vm.view"]

            alice_direct_b, alice_direct_h = await sign_in("alice")
            try:
                force_allowed = await alice_direct_b.post(
                    f"{BASE}/vms/{alice_vm.id}/force-stop",
                    json={"expected_generation": 1, "reason": "granted direct permission"},
                    headers={**alice_direct_h, "Idempotency-Key": str(uuid4())},
                )
                assert force_allowed.status_code != 403

                sg_now_denied = await alice_direct_b.post(
                    f"{BASE}/security-groups",
                    json={
                        "name": "alice-sg-2",
                        "rules": [
                            {
                                "direction": "in",
                                "action": "accept",
                                "protocol": "tcp",
                                "port_start": 443,
                                "port_end": 443,
                            }
                        ],
                    },
                    headers=alice_direct_h,
                )
                assert sg_now_denied.status_code == 403
            finally:
                await alice_direct_b.aclose()
        finally:
            await admin_b.aclose()
            await bob_b.aclose()
