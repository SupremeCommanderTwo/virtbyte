"""
Tests for local user account login, self-profile editing, and admin user management.
"""

from harness import ORIGIN, LocalBackend, local_settings, running_backend

from virtbyte_backend.domain.role_defaults import ROLE_OPERATOR_ID, ROLE_PROJECT_ADMIN_ID
from virtbyte_backend.models import DEFAULT_PROJECT_ID, IdentityUser
from virtbyte_backend.security.passwords import hash_password
from virtbyte_backend.services.identity import LOCAL_ACCOUNT_ISSUER


async def _csrf(local: LocalBackend) -> dict[str, str]:
    token = (await local.browser.get("/auth/session")).json()["csrf_token"]
    return {"x-csrf-token": token or "", "origin": ORIGIN}


async def test_admin_user_lifecycle_and_self_profile_editing(local: LocalBackend) -> None:
    headers = await _csrf(local)

    created = await local.browser.post(
        "/api/v1/identity/users",
        headers=headers,
        json={
            "username": "jdoe",
            "display_name": "Jane Doe",
            "password": "secret-password",
            "full_name": "Jane Elizabeth Doe",
            "email": "jane@virtbyte.local",
            "job_title": "SRE",
            "timezone": "UTC",
            "platform_admin": False,
            "project_roles": [{"project_id": str(DEFAULT_PROJECT_ID), "role_id": str(ROLE_OPERATOR_ID)}],
        },
    )
    assert created.status_code == 201
    user = created.json()
    assert user["username"] == "jdoe"
    assert len(user["project_roles"]) == 1
    role_entry = user["project_roles"][0]
    assert role_entry["project_id"] == str(DEFAULT_PROJECT_ID)
    assert role_entry["role_id"] == str(ROLE_OPERATOR_ID)
    assert role_entry["role_name"] == "Operator"
    assert role_entry["scope"] == "all"
    assert role_entry["permissions"] == []
    assert "vm.operate" in role_entry["effective_permissions"]

    listed = await local.browser.get("/api/v1/identity/users")
    assert listed.status_code == 200
    assert [u["username"] for u in listed.json()] == ["jdoe"]

    updated = await local.browser.patch(
        f"/api/v1/identity/users/{user['id']}",
        headers=headers,
        json={
            "job_title": "Principal SRE",
            "platform_admin": True,
            "project_roles": [
                {
                    "project_id": str(DEFAULT_PROJECT_ID),
                    "role_id": str(ROLE_PROJECT_ADMIN_ID),
                    "permissions": ["automation.manage"],
                }
            ],
        },
    )
    assert updated.status_code == 200
    assert updated.json()["job_title"] == "Principal SRE"
    assert updated.json()["platform_admin"] is True
    assert updated.json()["project_roles"][0]["role_id"] == str(ROLE_PROJECT_ADMIN_ID)
    assert updated.json()["project_roles"][0]["permissions"] == ["automation.manage"]

    deleted = await local.browser.delete(f"/api/v1/identity/users/{user['id']}", headers=headers)
    assert deleted.status_code == 204
    assert (await local.browser.get("/api/v1/identity/users")).json() == []


async def test_local_login_required_mode_enforces_credentials_and_profile_updates(database_url: str) -> None:
    settings = local_settings(database_url, local_require_login=True)
    async with running_backend(settings) as backend:
        async with backend.services.database.transaction() as session:
            session.add(
                IdentityUser(
                    issuer=LOCAL_ACCOUNT_ISSUER,
                    subject="admin",
                    username="admin",
                    display_name="Alex Admin",
                    email="admin@virtbyte.local",
                    password_hash=hash_password("pass1234"),
                    platform_admin=True,
                )
            )

        async with backend.browser() as browser:
            unauth = await browser.get("/auth/session")
            assert unauth.status_code == 200
            assert unauth.json()["authenticated"] is False
            assert (await browser.get("/api/v1/profile")).status_code == 401

            bad = await browser.post("/auth/local/login", json={"username": "admin", "password": "wrong"})
            assert bad.status_code == 401

            logged_in = await browser.post("/auth/local/login", json={"username": "admin", "password": "pass1234"})
            assert logged_in.status_code == 200
            info = logged_in.json()
            assert info["authenticated"] is True
            assert info["username"] == "admin"
            assert info["can_sign_out"] is True

            csrf_headers = {"x-csrf-token": info["csrf_token"], "origin": ORIGIN}
            profile = await browser.patch(
                "/api/v1/profile",
                headers=csrf_headers,
                json={
                    "display_name": "Alex Updated",
                    "full_name": "Alex Mercer",
                    "email": "alex@virtbyte.local",
                    "job_title": "Lead Architect",
                    "timezone": "Asia/Novosibirsk",
                    "bio": "Cluster lead",
                    "current_password": "pass1234",
                    "new_password": "newpass1234",
                },
            )
            assert profile.status_code == 200
            assert profile.json()["display_name"] == "Alex Updated"
            assert profile.json()["timezone"] == "Asia/Novosibirsk"

            await browser.post("/auth/logout", headers=csrf_headers)
            assert (await browser.get("/auth/session")).json()["authenticated"] is False

            relogin = await browser.post("/auth/local/login", json={"username": "admin", "password": "newpass1234"})
            assert relogin.status_code == 200
