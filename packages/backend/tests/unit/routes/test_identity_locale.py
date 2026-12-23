"""
Tests for persistent user UI locale preferences across session and profile routes.
"""

from harness import ORIGIN, LocalBackend, local_settings, running_backend

from virtbyte_backend.models import IdentityUser
from virtbyte_backend.security.passwords import hash_password
from virtbyte_backend.services.identity import LOCAL_ACCOUNT_ISSUER


async def test_user_locale_persists_through_profile_and_session(database_url: str) -> None:
    settings = local_settings(database_url, local_require_login=True)
    async with running_backend(settings) as backend:
        async with backend.services.database.transaction() as session:
            session.add(
                IdentityUser(
                    issuer=LOCAL_ACCOUNT_ISSUER,
                    subject="locale-admin",
                    username="locale-admin",
                    display_name="Locale Admin",
                    password_hash=hash_password("pass1234"),
                    platform_admin=True,
                )
            )

        async with backend.browser() as browser:
            login = await browser.post("/auth/local/login", json={"username": "locale-admin", "password": "pass1234"})
            assert login.status_code == 200
            info = login.json()
            assert info["locale"] is None

            csrf_headers = {"x-csrf-token": info["csrf_token"], "origin": ORIGIN}

            invalid = await browser.patch("/api/v1/profile/locale", headers=csrf_headers, json={"locale": "fr"})
            assert invalid.status_code == 422

            updated = await browser.patch("/api/v1/profile/locale", headers=csrf_headers, json={"locale": "ru"})
            assert updated.status_code == 200
            assert updated.json() == {"locale": "ru"}

            session_res = await browser.get("/auth/session")
            assert session_res.status_code == 200
            assert session_res.json()["locale"] == "ru"

            profile_res = await browser.patch(
                "/api/v1/profile",
                headers=csrf_headers,
                json={"display_name": "Locale Admin", "timezone": "UTC", "locale": "zh"},
            )
            assert profile_res.status_code == 200
            assert profile_res.json()["locale"] == "zh"
            assert (await browser.get("/api/v1/profile")).json()["locale"] == "zh"

            reset = await browser.patch("/api/v1/profile/locale", headers=csrf_headers, json={"locale": None})
            assert reset.status_code == 200
            assert reset.json() == {"locale": None}
            assert (await browser.get("/auth/session")).json()["locale"] is None


async def test_loopback_operator_locale_patch_succeeds_without_db_user(local: LocalBackend) -> None:
    session = (await local.browser.get("/auth/session")).json()
    headers = {"x-csrf-token": session["csrf_token"], "origin": ORIGIN}

    res = await local.browser.patch("/api/v1/profile/locale", headers=headers, json={"locale": "de"})
    assert res.status_code == 200
    assert res.json() == {"locale": "de"}
