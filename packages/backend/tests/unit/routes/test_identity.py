"""
Signing in through the fake OIDC provider, and everything that must fail.
"""

from datetime import timedelta

import pytest
from fake_provider import CLIENT_ID, ISSUER
from harness import Backend, running_backend
from sqlalchemy import func, select

from virtbyte_backend.models import BrowserSession, IdentityUser


async def user_count(backend: Backend) -> int:
    async with backend.services.database.transaction() as session:
        return await session.scalar(select(func.count()).select_from(IdentityUser)) or 0


async def test_a_valid_sign_in_creates_a_session(backend: Backend) -> None:
    async with backend.browser() as browser:
        callback = await backend.sign_in(browser, name="Alice Liddell")
        session = (await browser.get("/auth/session")).json()

    assert callback.status_code == 303
    assert session["authenticated"] is True
    assert session["display_name"] == "Alice Liddell"
    assert session["platform_admin"] is False
    assert session["project_roles"] == []
    assert session["csrf_token"]


async def test_the_session_cookie_is_hardened_and_responses_are_not_cached(backend: Backend) -> None:
    async with backend.browser() as browser:
        callback = await backend.sign_in(browser)

    cookie = callback.headers["set-cookie"].lower()
    assert "virtbyte_session=" in cookie
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert callback.headers["cache-control"] == "no-store"
    assert callback.headers["referrer-policy"] == "no-referrer"


async def test_the_provider_receives_a_pkce_verifier_and_no_state(backend: Backend) -> None:
    async with backend.browser() as browser:
        login = await browser.get("/auth/login")
        await backend.sign_in(browser)

    assert "code_challenge_method=S256" in login.headers["location"]
    assert "scope=openid+profile" in login.headers["location"]
    assert "code_verifier" in backend.provider.token_requests[0]


async def test_a_callback_cannot_be_replayed(backend: Backend) -> None:
    async with backend.browser() as browser:
        login = await browser.get("/auth/login")
        callback = backend.provider.approve(login.headers["location"])
        path = callback.removeprefix("http://localhost:8000")

        first = await browser.get(path)
        second = await browser.get(path)

    assert first.status_code == 303
    assert second.status_code == 400


async def test_another_browser_cannot_finish_a_sign_in_it_did_not_start(backend: Backend) -> None:
    async with backend.browser() as victim, backend.browser() as attacker:
        login = await victim.get("/auth/login")
        callback = backend.provider.approve(login.headers["location"])

        stolen = await attacker.get(callback.removeprefix("http://localhost:8000"))

    assert stolen.status_code == 400
    assert await user_count(backend) == 0


async def test_a_guessed_state_is_rejected(backend: Backend) -> None:
    async with backend.browser() as browser:
        await browser.get("/auth/login")

        response = await browser.get("/auth/callback?code=x&state=guess")

    assert response.status_code == 400


@pytest.mark.parametrize(
    "override",
    [
        pytest.param({"nonce": "another-nonce"}, id="wrong-nonce"),
        pytest.param({"iss": "http://localhost:9000/realms/evil"}, id="wrong-issuer"),
        pytest.param({"aud": "another-client"}, id="wrong-audience"),
        pytest.param({"exp": 1}, id="expired"),
        pytest.param({"azp": "another-client"}, id="wrong-authorized-party"),
        pytest.param({"aud": [CLIENT_ID, "other"]}, id="many-audiences-without-azp"),
        pytest.param({"at_hash": "AAAAAAAAAAAAAAAAAAAAAA"}, id="wrong-access-token-hash"),
        pytest.param({"sub": ""}, id="empty-subject"),
    ],
)
async def test_an_invalid_id_token_never_creates_a_user_or_session(
    backend: Backend, override: dict[str, object]
) -> None:
    async with backend.browser() as browser:
        response = await backend.sign_in(browser, overrides=override)
        session = (await browser.get("/auth/session")).json()

    assert response.status_code == 400
    assert session["authenticated"] is False
    assert await user_count(backend) == 0


async def test_an_id_token_signed_with_an_unpublished_key_is_rejected(backend: Backend) -> None:
    async with backend.browser() as browser:
        response = await backend.sign_in(browser, sign_with_other_key=True)

    assert response.status_code == 400
    assert await user_count(backend) == 0


async def test_a_second_audience_is_accepted_with_a_matching_azp(backend: Backend) -> None:
    async with backend.browser() as browser:
        response = await backend.sign_in(browser, overrides={"aud": [CLIENT_ID, "account"], "azp": CLIENT_ID})

    assert response.status_code == 303


async def test_a_returning_user_keeps_one_identity(backend: Backend) -> None:
    async with backend.browser() as first, backend.browser() as second:
        await backend.sign_in(first, name="Old name")
        await backend.sign_in(second, name="New name")

    users = await backend.services.identity.list_users()
    assert [user.display_name for user in users] == ["New name"]
    assert users[0].issuer == ISSUER


async def test_a_session_ends_at_the_token_expiry(backend: Backend) -> None:
    async with backend.browser() as browser:
        await backend.sign_in(browser)
        backend.clock.advance(timedelta(hours=9))

        session = (await browser.get("/auth/session")).json()

    assert session["authenticated"] is False


async def test_a_disabled_user_cannot_sign_in(backend: Backend) -> None:
    async with backend.browser() as browser:
        await backend.sign_in(browser)
    [user] = await backend.services.identity.list_users()
    await backend.services.identity.set_user(user.id, platform_admin=False, disabled=True, actor="test")

    async with backend.browser() as browser:
        response = await backend.sign_in(browser)

    assert response.status_code == 400


async def test_changing_a_users_authority_ends_their_sessions(backend: Backend) -> None:
    async with backend.browser() as browser:
        await backend.sign_in(browser)
        [user] = await backend.services.identity.list_users()

        await backend.services.identity.set_user(user.id, platform_admin=True, disabled=False, actor="test")
        session = (await browser.get("/auth/session")).json()

    assert session["authenticated"] is False


async def test_logout_needs_csrf_proof_and_then_ends_the_session(backend: Backend) -> None:
    async with backend.browser() as browser:
        await backend.sign_in(browser)
        token = (await browser.get("/auth/session")).json()["csrf_token"]

        without_proof = await browser.post("/auth/logout")
        wrong_origin = await browser.post(
            "/auth/logout", headers={"x-csrf-token": token, "origin": "http://evil.example"}
        )
        logged_out = await browser.post(
            "/auth/logout", headers={"x-csrf-token": token, "origin": "http://localhost:8000"}
        )
        session = (await browser.get("/auth/session")).json()

    assert without_proof.status_code == 403
    assert wrong_origin.status_code == 403
    assert logged_out.status_code == 200
    assert session["authenticated"] is False


async def test_the_database_holds_only_hashes_of_tokens(backend: Backend) -> None:
    async with backend.browser() as browser:
        callback = await backend.sign_in(browser)
    token = callback.cookies["virtbyte_session"]

    async with backend.services.database.transaction() as session:
        stored = (await session.scalars(select(BrowserSession.token_hash))).all()

    assert len(stored) == 1
    assert token.encode() not in stored
    assert len(stored[0]) == 32


async def test_discovery_with_a_different_issuer_is_refused(database_url: str) -> None:
    from fake_provider import FakeProvider
    from harness import oidc_settings

    provider = FakeProvider(discovery_issuer="http://localhost:9000/realms/other")

    async with running_backend(oidc_settings(database_url), provider) as backend, backend.browser() as browser:
        response = await browser.get("/auth/login")

    assert response.status_code == 503


async def test_a_redirecting_provider_is_not_followed(database_url: str) -> None:
    from fake_provider import FakeProvider
    from harness import oidc_settings

    provider = FakeProvider(redirect_discovery=True)

    async with running_backend(oidc_settings(database_url), provider) as backend, backend.browser() as browser:
        response = await browser.get("/auth/login")

    assert response.status_code == 503


async def test_an_oversized_provider_response_is_refused(database_url: str) -> None:
    from fake_provider import FakeProvider
    from harness import oidc_settings

    provider = FakeProvider(oversized_jwks=True)

    async with running_backend(oidc_settings(database_url), provider) as backend, backend.browser() as browser:
        response = await backend.sign_in(browser)

    assert response.status_code == 400
