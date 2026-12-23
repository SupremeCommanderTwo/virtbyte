"""
The local operator mode: loopback only, with CSRF on mutations.
"""

from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from virtbyte_backend.dependencies import require_inventory_visibility
from virtbyte_backend.domain.permissions import PERMISSION_CATALOG, InventoryVisibility
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.main import create_app
from virtbyte_backend.settings import BackendSettings

ORIGIN = "http://localhost:8000"


@pytest.fixture
async def app(database_url: str) -> AsyncIterator[FastAPI]:
    application = create_app(BackendSettings(database_url=database_url))
    async with application.router.lifespan_context(application):
        yield application


def browser(app: FastAPI, host: str = "localhost:8000") -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://" + host, headers={"host": host})


async def test_the_local_operator_has_platform_authority(app: FastAPI) -> None:
    async with browser(app) as client:
        session = (await client.get("/auth/session")).json()
        projects = (await client.get("/api/v1/projects")).json()

    assert session["mode"] == "local"
    assert session["authenticated"] is True
    assert session["platform_admin"] is True
    assert [item["name"] for item in projects["items"]] == ["Default"]


async def test_a_non_loopback_host_is_refused(app: FastAPI) -> None:
    async with browser(app, "virtbyte.example.com") as client:
        response = await client.get("/api/v1/projects")

    assert response.status_code == 403


async def test_operator_host_parsing_handles_ipv6_and_rejects_malformed_authority(app: FastAPI) -> None:
    async with browser(app) as client:
        for host in ("[::1]", "[::1]:8000", "LOCALHOST"):
            assert (await client.get("/api/v1/projects", headers={"host": host})).status_code == 200

        for host in ("evil.example@localhost", "localhost:bad", "localhost/path"):
            assert (await client.get("/api/v1/projects", headers={"host": host})).status_code == 403


async def test_local_mutations_need_the_csrf_proof(app: FastAPI) -> None:
    async with browser(app) as client:
        token = (await client.get("/auth/session")).json()["csrf_token"]

        refused = await client.post("/api/v1/projects", json={"name": "A"})
        created = await client.post(
            "/api/v1/projects", json={"name": "A"}, headers={"x-csrf-token": token, "origin": ORIGIN}
        )

    assert refused.status_code == 403
    assert created.status_code == 201


async def test_login_is_unavailable_without_oidc(app: FastAPI) -> None:
    async with browser(app) as client:
        response = await client.get("/auth/login")

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("visibility", "allowed"),
    [
        (
            InventoryVisibility.NETWORK,
            {
                "network.view",
                "network.manage",
                "security_group.manage",
                "host_network.manage",
                "vm.provision",
                "vm.adopt",
            },
        ),
        (
            InventoryVisibility.STORAGE_POOL,
            {"storage.view", "storage.manage", "vm.provision", "vm.adopt", "disk.view", "disk.manage"},
        ),
    ],
)
async def test_inventory_visibility_preserves_permission_policy(
    visibility: InventoryVisibility, allowed: set[str]
) -> None:
    """
    Check each catalog grant independently, plus a caller with no grants and platform authority.

    :param visibility: target shared infrastructure inventory.
    :param allowed: existing explicit permission policy for that inventory.
    """
    guard = require_inventory_visibility(visibility)
    project_id = uuid4()
    user_id = uuid4()

    for capability in PERMISSION_CATALOG:
        principal = Principal(user_id, "Member", False, permissions={project_id: frozenset({capability})})
        if capability in allowed:
            assert await guard(principal) is principal
        else:
            with pytest.raises(HTTPException) as error:
                await guard(principal)
            assert error.value.status_code == 403
            assert error.value.detail == f"{visibility} visibility required"

    with pytest.raises(HTTPException) as error:
        await guard(Principal(user_id, "Member", False))
    assert error.value.status_code == 403

    admin = Principal(user_id, "Admin", True)
    assert await guard(admin) is admin
