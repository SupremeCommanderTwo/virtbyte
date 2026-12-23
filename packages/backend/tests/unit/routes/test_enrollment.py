"""
Invitations over HTTP, and the bootstrap listener's refusals.
"""

import httpx
from harness import LocalBackend

from virtbyte_backend.models import DEFAULT_CLUSTER_ID

BASE = f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/enrollments"


async def test_an_invitation_returns_the_token_once(local: LocalBackend) -> None:
    created = await local.post(BASE, {"name": "node-1", "kind": "local"})
    body = created.json()
    listed = (await local.browser.get(BASE)).json()
    fetched = await local.browser.get(f"{BASE}/{body['enrollment']['id']}")

    assert created.status_code == 201
    assert len(body["token"]) >= 40
    assert body["server_pin"].startswith("sha256:")
    assert "--server-pin" in body["command"]
    assert body["token"] not in body["command"]
    assert body["enrollment"]["status"] == "ready"
    assert body["enrollment"]["agent_url"] == "https://127.0.0.1:8443"
    assert "token" not in fetched.json()
    assert all("token" not in item for item in listed["items"])


async def test_the_database_stores_only_a_hash_of_the_token(local: LocalBackend) -> None:
    from sqlalchemy import select

    from virtbyte_backend.models import Enrollment

    body = (await local.post(BASE, {"name": "n", "kind": "local"})).json()

    async with local.services.database.transaction() as session:
        [stored] = (await session.scalars(select(Enrollment))).all()
    assert body["token"].encode() not in stored.token_hash
    assert len(stored.token_hash) == 32


async def test_a_remote_invitation_needs_a_non_loopback_url(local: LocalBackend) -> None:
    missing = await local.post(BASE, {"name": "n", "kind": "remote"})
    loopback = await local.post(BASE, {"name": "n", "kind": "remote", "agent_url": "https://127.0.0.1:8443"})
    valid = await local.post(BASE, {"name": "n", "kind": "remote", "agent_url": "https://agent.example.com:8443"})

    assert (missing.status_code, loopback.status_code) == (422, 422)
    assert valid.status_code == 201


async def test_an_unused_invitation_can_be_revoked(local: LocalBackend) -> None:
    created = (await local.post(BASE, {"name": "n", "kind": "local"})).json()
    identifier = created["enrollment"]["id"]

    revoked = await local.post(f"{BASE}/{identifier}/revoke")

    assert revoked.json()["status"] == "revoked"


async def test_an_unknown_cluster_or_invitation_is_not_found(local: LocalBackend) -> None:
    ghost = "01900000-0000-7000-8000-0000000000aa"

    missing_cluster = await local.post(f"/api/v1/clusters/{ghost}/enrollments", {"name": "n", "kind": "local"})
    missing_invitation = await local.browser.get(f"{BASE}/{ghost}")

    assert missing_cluster.status_code == 404
    assert missing_invitation.status_code == 404


async def test_at_most_one_hundred_unused_invitations_exist(local: LocalBackend) -> None:
    for number in range(100):
        response = await local.post(BASE, {"name": f"n{number}", "kind": "local"})
        assert response.status_code == 201

    over = await local.post(BASE, {"name": "one-too-many", "kind": "local"})

    assert over.status_code == 409


async def test_invitations_need_csrf_and_known_fields(local: LocalBackend) -> None:
    no_proof = await local.browser.post(BASE, json={"name": "n", "kind": "local"})
    extra = await local.post(BASE, {"name": "n", "kind": "local", "admin": True})
    bad_kind = await local.post(BASE, {"name": "n", "kind": "cloud"})

    assert no_proof.status_code == 403
    assert extra.status_code == bad_kind.status_code == 422


async def test_enrollment_is_unavailable_when_not_configured(database_url: str) -> None:
    from harness import local_settings, running_local_backend

    async with running_local_backend(local_settings(database_url)) as backend:
        response = await backend.post(BASE, {"name": "n", "kind": "local"})

    assert response.status_code == 503


async def _bootstrap(local: LocalBackend, token: str, csr: str = "x") -> httpx.Response:
    from virtbyte_backend.main import create_bootstrap_app

    app = create_bootstrap_app(local.services.settings, clock=local.clock)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://b") as c,
    ):
        return await c.post("/agent/v1/enroll", json={"csr_pem": csr}, headers={"authorization": f"Bearer {token}"})


async def test_the_bootstrap_refuses_without_saying_why(local: LocalBackend) -> None:
    malformed = await _bootstrap(local, "short")
    unknown = await _bootstrap(local, "a" * 43)

    assert malformed.status_code == unknown.status_code == 403
    assert malformed.json() == unknown.json()
