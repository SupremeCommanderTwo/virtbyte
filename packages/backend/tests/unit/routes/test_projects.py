"""
Project visibility, pagination and creation, as seen over HTTP.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from uuid import UUID

import httpx
import pytest
from harness import ORIGIN, Backend
from sqlalchemy import select

from virtbyte_backend.domain.identity_inputs import MembershipAssignment
from virtbyte_backend.domain.role_defaults import ROLE_OPERATOR_ID, ROLE_VIEWER_ID
from virtbyte_backend.models import DEFAULT_PROJECT_ID, IdentityEvent, Project


async def make_projects(backend: Backend, count: int) -> list[UUID]:
    async with backend.services.database.transaction() as session:
        projects = [Project(name=f"project-{number}") for number in range(count)]
        session.add_all(projects)
    return sorted(project.id for project in projects)


type SignIn = Callable[[Backend, str], Awaitable[tuple[httpx.AsyncClient, UUID]]]


@pytest.fixture
async def sign_in_as() -> AsyncIterator[SignIn]:
    """
    Return a function that signs a user in; the browsers close afterwards.
    """
    browsers: list[httpx.AsyncClient] = []

    async def sign_in(backend: Backend, subject: str) -> tuple[httpx.AsyncClient, UUID]:
        browser = backend.browser()
        browsers.append(browser)
        await backend.sign_in(browser, subject=subject, name=subject)
        users = await backend.services.identity.list_users()
        return browser, next(user.id for user in users if user.subject == subject)

    yield sign_in

    for browser in browsers:
        await browser.aclose()


def proof(token: str) -> dict[str, str]:
    return {"x-csrf-token": token, "origin": ORIGIN}


async def test_nobody_signed_in_gets_401(backend: Backend) -> None:
    async with backend.browser() as browser:
        response = await browser.get("/api/v1/projects")

    assert response.status_code == 401


async def test_a_user_without_memberships_sees_no_projects(backend: Backend, sign_in_as: SignIn) -> None:
    browser, _ = await sign_in_as(backend, "nobody")

    page = (await browser.get("/api/v1/projects")).json()

    assert page == {"items": [], "next_after": None}


async def test_pages_are_filtered_by_membership_before_the_limit(backend: Backend, sign_in_as: SignIn) -> None:
    projects = await make_projects(backend, 6)
    browser, user = await sign_in_as(backend, "bob")
    visible = projects[1::2]
    for project_id in visible:
        await backend.services.identity.set_member(user, project_id, MembershipAssignment(ROLE_VIEWER_ID), actor="test")

    first = (await browser.get("/api/v1/projects?limit=2")).json()
    second = (await browser.get(f"/api/v1/projects?limit=2&after={first['next_after']}")).json()

    assert [item["id"] for item in first["items"]] == [str(i) for i in visible[:2]]
    assert [item["id"] for item in second["items"]] == [str(visible[2])]
    assert second["next_after"] is None


async def test_an_unassigned_project_looks_like_a_missing_one(backend: Backend, sign_in_as: SignIn) -> None:
    [hidden] = await make_projects(backend, 1)
    browser, _ = await sign_in_as(backend, "bob")

    unassigned = await browser.get(f"/api/v1/projects/{hidden}")
    missing = await browser.get("/api/v1/projects/01900000-0000-7000-8000-0000000000ff")

    assert unassigned.status_code == missing.status_code == 404
    assert unassigned.json() == missing.json()


async def test_membership_changes_take_effect_on_the_next_request(backend: Backend, sign_in_as: SignIn) -> None:
    browser, user = await sign_in_as(backend, "carol")
    path = f"/api/v1/projects/{DEFAULT_PROJECT_ID}"

    before = await browser.get(path)
    await backend.services.identity.set_member(
        user, DEFAULT_PROJECT_ID, MembershipAssignment(ROLE_OPERATOR_ID), actor="test"
    )
    granted = await browser.get(path)
    await backend.services.identity.set_member(user, DEFAULT_PROJECT_ID, MembershipAssignment(None), actor="test")
    revoked = await browser.get(path)

    assert [before.status_code, granted.status_code, revoked.status_code] == [404, 200, 404]


async def test_a_platform_admin_sees_every_project(backend: Backend, sign_in_as: SignIn) -> None:
    await make_projects(backend, 3)
    browser, user = await sign_in_as(backend, "root")
    await backend.services.identity.set_user(user, platform_admin=True, disabled=False, actor="test")
    await backend.sign_in(browser, subject="root", name="root")

    page = (await browser.get("/api/v1/projects")).json()

    assert len(page["items"]) == 4


async def test_only_platform_admins_create_projects_and_it_is_audited(backend: Backend, sign_in_as: SignIn) -> None:
    browser, user = await sign_in_as(backend, "dave")
    token = (await browser.get("/auth/session")).json()["csrf_token"]
    denied = await browser.post("/api/v1/projects", json={"name": "New"}, headers=proof(token))
    await backend.services.identity.set_user(user, platform_admin=True, disabled=False, actor="test")
    await backend.sign_in(browser, subject="dave", name="dave")
    token = (await browser.get("/auth/session")).json()["csrf_token"]
    no_proof = await browser.post("/api/v1/projects", json={"name": "New"})
    created = await browser.post("/api/v1/projects", json={"name": "New", "max_vms": 5}, headers=proof(token))
    duplicate = await browser.post("/api/v1/projects", json={"name": "NEW"}, headers=proof(token))

    assert denied.status_code == 403
    assert no_proof.status_code == 403
    assert created.status_code == 201
    assert created.json()["max_vms"] == 5
    assert duplicate.status_code == 409
    async with backend.services.database.transaction() as session:
        events = (await session.scalars(select(IdentityEvent))).all()
    [event] = [e for e in events if e.action == "project.create"]
    assert event.actor == f"user:{user}"
    assert str(event.project_id) == created.json()["id"]


async def test_invalid_project_requests_are_rejected(backend: Backend, sign_in_as: SignIn) -> None:
    browser, user = await sign_in_as(backend, "erin")
    await backend.services.identity.set_user(user, platform_admin=True, disabled=False, actor="test")
    await backend.sign_in(browser, subject="erin", name="erin")

    token = (await browser.get("/auth/session")).json()["csrf_token"]
    empty = await browser.post("/api/v1/projects", json={"name": ""}, headers=proof(token))
    extra = await browser.post("/api/v1/projects", json={"name": "x", "owner": "me"}, headers=proof(token))
    negative = await browser.post("/api/v1/projects", json={"name": "x", "max_vms": -1}, headers=proof(token))
    oversized_page = await browser.get("/api/v1/projects?limit=100000")

    assert {empty.status_code, extra.status_code, negative.status_code} == {422}
    assert oversized_page.status_code == 422


async def test_project_page_retains_its_larger_limit(backend: Backend, sign_in_as: SignIn) -> None:
    browser, _ = await sign_in_as(backend, "viewer")
    accepted = await browser.get("/api/v1/projects", params={"limit": 200})
    rejected = await browser.get("/api/v1/projects", params={"limit": 201})

    assert accepted.status_code == 200
    assert rejected.status_code == 422
