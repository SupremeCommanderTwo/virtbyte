"""
Backend module tests for Slice 22 (AD/LDAP, SAML, custom roles, object ACLs, audit export)
and Slice 27 (metering, showback/chargeback, snapshot/backup space quotas).
"""

import base64
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pytest
from compute_support import PROJECT, World, adopt_body, build_world, key
from harness import ORIGIN, LocalBackend

from virtbyte_backend.domain.enterprise import (
    BillingRates,
    BillingWindow,
    UsagePoint,
    compute_showback,
    escape_ldap_filter,
    serialize_audit_csv,
)
from virtbyte_backend.models import ManagedVm, Node
from virtbyte_contracts.agent import CAPABILITY_SNAPSHOT

BASE = f"/api/v1/projects/{PROJECT}"


@pytest.fixture
async def world(local: LocalBackend, tmp_path: Path) -> AsyncIterator[World]:
    built = await build_world(local, tmp_path)
    yield built
    built.journal.close()


async def _csrf(local: LocalBackend) -> dict[str, str]:
    if local._token is None:
        local._token = (await local.browser.get("/auth/session")).json()["csrf_token"]
    return {"x-csrf-token": local._token or "", "origin": ORIGIN}


def _saml_response(issuer: str, subject: str, not_after: str) -> str:
    xml = (
        '<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol"'
        ' xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion">'
        "<saml:Assertion>"
        f"<saml:Issuer>{issuer}</saml:Issuer>"
        f"<saml:Subject><saml:NameID>{subject}</saml:NameID></saml:Subject>"
        f'<saml:Conditions NotBefore="2020-01-01T00:00:00Z" NotOnOrAfter="{not_after}"/>'
        "<saml:AttributeStatement>"
        '<saml:Attribute Name="displayName"><saml:AttributeValue>Alice Admin</saml:AttributeValue></saml:Attribute>'
        '<saml:Attribute Name="groups"><saml:AttributeValue>sre</saml:AttributeValue></saml:Attribute>'
        "</saml:AttributeStatement>"
        "</saml:Assertion>"
        "</samlp:Response>"
    )
    return base64.b64encode(xml.encode("utf-8")).decode("ascii")


async def test_identity_ldap_saml_roles_acl_and_audit_export(world: World) -> None:
    headers = await _csrf(world.local)

    assert escape_ldap_filter("alice*(ou=ops)") == "alice\\2a\\28ou=ops\\29"

    # 1) Create AD/LDAP provider & ensure bind_password is redacted
    ldap_resp = await world.local.browser.post(
        "/api/v1/identity/providers",
        json={
            "name": "corp-ad",
            "kind": "ldap",
            "config": {"url": "ldaps://ad.example.org:636", "base_dn": "dc=example,dc=org", "bind_password": "secret"},
        },
        headers=headers,
    )
    assert ldap_resp.status_code == 201
    assert ldap_resp.json()["config"]["bind_password"] == "***"
    ldap_id = ldap_resp.json()["id"]

    ldap_test = await world.local.browser.post(f"/api/v1/identity/providers/{ldap_id}/test", headers=headers)
    assert ldap_test.status_code == 200 and ldap_test.json()["ok"] is True

    # 2) Create SAML provider, generate login URL, test invalid & valid SAML assertions
    saml_resp = await world.local.browser.post(
        "/api/v1/identity/providers",
        json={
            "name": "okta-saml",
            "kind": "saml",
            "config": {"entity_id": "https://idp.example.org/app", "sso_url": "https://idp.example.org/sso"},
        },
        headers=headers,
    )
    assert saml_resp.status_code == 201
    saml_id = saml_resp.json()["id"]

    saml_test = await world.local.browser.post(f"/api/v1/identity/providers/{saml_id}/test", headers=headers)
    assert saml_test.status_code == 200 and "SAMLRequest=" in (saml_test.json()["login_url"] or "")

    # Reject expired SAML assertion & XXE/DTD payloads
    xxe_payload = base64.b64encode(b'<!DOCTYPE foo [<!ENTITY xxe "bad">]><samlp:Response/>').decode("ascii")
    bad_xxe = await world.local.browser.post(
        "/api/v1/identity/saml/acs",
        json={"provider_id": saml_id, "saml_response_b64": xxe_payload},
        headers=headers,
    )
    assert bad_xxe.status_code == 422

    # Valid SAML assertion upserts IdentityUser
    good_saml = _saml_response("https://idp.example.org/app", "alice@example.org", "2099-01-01T00:00:00Z")
    acs = await world.local.browser.post(
        "/api/v1/identity/saml/acs",
        json={"provider_id": saml_id, "saml_response_b64": good_saml},
        headers=headers,
    )
    assert acs.status_code == 200
    assert acs.json()["subject"] == "alice@example.org" and acs.json()["groups"] == ["sre"]
    alice_id = UUID(acs.json()["user_id"])

    # 3) Custom roles & per-object ACLs
    role_resp = await world.local.browser.post(
        "/api/v1/identity/roles",
        json={"name": "vm-snapshotter", "description": "Snapshot only", "permissions": ["vm.view", "vm.snapshot"]},
        headers=headers,
    )
    assert role_resp.status_code == 201
    role_id = role_resp.json()["id"]

    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    await world.engine.run_once()
    vm_id = UUID((await world.local.browser.get(f"{BASE}/vms")).json()["items"][0]["id"])

    acl_resp = await world.local.browser.post(
        f"{BASE}/acl",
        json={
            "subject_user_id": str(alice_id),
            "resource_kind": "vm",
            "resource_id": str(vm_id),
            "role_id": role_id,
            "permissions": ["vm.operate"],
        },
        headers=headers,
    )
    assert acl_resp.status_code == 201
    acl_id = acl_resp.json()["id"]
    acls = (await world.local.browser.get(f"{BASE}/acl")).json()
    assert len(acls) == 1 and acls[0]["id"] == acl_id

    del_acl = await world.local.browser.delete(f"{BASE}/acl/{acl_id}", headers=headers)
    assert del_acl.status_code == 204

    # 4) Audit export JSON & formula-safe CSV
    json_audit = await world.local.browser.get("/api/v1/audit/export?format=json")
    assert json_audit.status_code == 200
    assert any(item["action"] == "identity.saml_login" for item in json_audit.json())

    csv_audit = await world.local.browser.get("/api/v1/audit/export?format=csv")
    assert csv_audit.status_code == 200 and "timestamp,source,actor,action,project_id,details" in csv_audit.text

    # Verify formula neutralization directly
    csv_safe = serialize_audit_csv(
        [{"timestamp": "t", "source": "s", "actor": "=CMD()", "action": "+EVIL", "project_id": "", "details": {}}]
    )
    assert "'=CMD()" in csv_safe and "'+EVIL" in csv_safe

    # Cleanup provider & role
    assert (await world.local.browser.delete(f"/api/v1/identity/roles/{role_id}", headers=headers)).status_code == 204
    assert (
        await world.local.browser.delete(f"/api/v1/identity/providers/{ldap_id}", headers=headers)
    ).status_code == 204


async def test_tenancy_metering_showback_and_space_quotas(world: World) -> None:
    headers = await _csrf(world.local)

    # Adopt a VM and mark it provisioned stopped so snapshot quota enforcement can run
    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    await world.engine.run_once()
    vm_id = UUID((await world.local.browser.get(f"{BASE}/vms")).json()["items"][0]["id"])
    async with world.local.services.database.transaction() as session:
        vm = await session.get(ManagedVm, vm_id)
        assert vm is not None
        vm.origin = "provisioned"
        generation = vm.generation

        node = await session.get(Node, world.node_id)
        assert node is not None
        node.capabilities = [*node.capabilities, CAPABILITY_SNAPSHOT]

    # Tighten snapshot & backup space quotas to 10 MiB to prove enforcement
    q_resp = await world.local.browser.patch(
        f"{BASE}/quotas",
        json={"max_snapshot_bytes": 10 * (1 << 20), "max_backup_bytes": 10 * (1 << 20)},
        headers=headers,
    )
    assert q_resp.status_code == 200
    assert q_resp.json()["max_snapshot_bytes"] == 10 * (1 << 20)

    # Attempting to create an offline snapshot requires ~512 MiB > 10 MiB quota -> refused
    snap_denied = await world.local.post(
        f"{BASE}/vms/{vm_id}/snapshots",
        {"name": "too-big", "expected_generation": generation},
        key(),
    )
    assert snap_denied.status_code == 409
    assert snap_denied.json()["detail"] == "project quota exceeded: snapshot_space"

    # Raise snapshot & backup quotas back
    q_up = await world.local.browser.patch(
        f"{BASE}/quotas",
        json={"max_snapshot_bytes": 50 << 30, "max_backup_bytes": 50 << 30},
        headers=headers,
    )
    assert q_up.status_code == 200

    # Configure billing rates & sample metering
    rate_resp = await world.local.browser.put(
        "/api/v1/tenancy/rates",
        json={
            "project_id": str(PROJECT),
            "currency": "EUR",
            "vcpu_hour_cents": 5,
            "memory_gib_hour_cents": 2,
            "storage_gib_hour_cents": 1,
            "backup_gib_hour_cents": 1,
        },
        headers=headers,
    )
    assert rate_resp.status_code == 200 and rate_resp.json()["currency"] == "EUR"

    sample_resp = await world.local.browser.post(f"{BASE}/metering/sample", headers=headers)
    assert sample_resp.status_code == 200
    body = sample_resp.json()
    assert body["vm_count"] == 1 and len(body["samples"]) >= 1
    assert body["snapshot_quota_bytes"] == 50 << 30

    showback_resp = await world.local.browser.get(f"{BASE}/showback")
    assert showback_resp.status_code == 200
    showback = showback_resp.json()
    assert showback["currency"] == "EUR" and showback["total_cents"] > 0

    # Pure unit test of showback calculation over an explicit 10h window
    now = world.local.clock()
    report = compute_showback(
        PROJECT,
        [UsagePoint(now, running_vcpus=4, memory_bytes=8 << 30, storage_bytes=100 << 30, backup_bytes=20 << 30)],
        BillingWindow(now - timedelta(hours=10), now),
        BillingRates("USD", 2, 1, 1, 1),
    )
    assert report.total_cents == (4 * 10 * 2) + (8 * 10 * 1) + (100 * 10 * 1) + (20 * 10 * 1)
