"""
The agent API, served over libvirtpy's in-memory daemon.
"""

import hashlib
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport

from virtbyte_agent.integrations.image_cache import ImageCache
from virtbyte_agent.lifespan import AgentComponents
from virtbyte_agent.main import create_app
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy, GuestHandlers
from virtbyte_agent.services.provisioner import Provisioner, ProvisioningArtifacts, ProvisioningPolicy
from virtbyte_contracts.observation import NodeObservation


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async def open_connection() -> AsyncLibvirtClient:
        return AsyncLibvirtClient(AsyncFakeTransport())

    app = create_app(open_connection)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://agent") as client,
    ):
        yield client


async def test_the_observation_has_host_data_and_reports_a_failing_hypervisor(http: httpx.AsyncClient) -> None:
    response = await http.get("/v1/observation")

    observation = NodeObservation.model_validate_json(response.content)
    assert response.status_code == 200
    assert observation.host is not None
    assert observation.host.logical_cpus >= 1
    # The fake daemon cannot answer driver queries: the failure is reported, not hidden.
    assert observation.hypervisor is None
    assert observation.hypervisor_error is not None


async def test_old_spike_paths_are_gone(http: httpx.AsyncClient) -> None:
    assert (await http.get("/v1/domains")).status_code == 404


async def test_without_the_opt_in_there_is_no_command_route(http: httpx.AsyncClient) -> None:
    response = await http.post("/v1/commands", json={})

    assert response.status_code == 404
    observation = NodeObservation.model_validate_json((await http.get("/v1/observation")).content)
    assert observation.capabilities == ["vm-domain-observation-v1"]


async def test_with_the_opt_in_commands_run_and_the_capability_is_advertised(tmp_path: Path) -> None:
    node, project, vm = uuid4(), uuid4(), uuid4()
    fake = AsyncLibvirtClient(AsyncFakeTransport())
    domain = await fake.define_domain(
        "<domain type='kvm'><name>vm1</name><memory unit='MiB'>512</memory>"
        "<vcpu>2</vcpu><os><type>hvm</type></os></domain>"
    )

    async def open_connection() -> AsyncLibvirtClient:
        return fake

    app = create_app(
        open_connection,
        AgentComponents(
            executor_factory=lambda client: CommandExecutor(
                client, CommandJournal(tmp_path / "operations"), CommandPolicy(node)
            )
        ),
    )
    body = {
        "command_id": str(uuid4()),
        "kind": "claim",
        "node_id": str(node),
        "project_id": str(project),
        "vm_id": str(vm),
        "libvirt_uuid": str(domain.uuid),
        "generation": 1,
        "deadline_unix_ms": 2_000_000_000_000,
    }
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http,
    ):
        answered = await http.post("/v1/commands", json=body)
        invalid = await http.post("/v1/commands", json={**body, "extra": 1})
        observation = NodeObservation.model_validate_json((await http.get("/v1/observation")).content)

    assert answered.json()["outcome"] == "succeeded"
    assert invalid.status_code == 422
    assert observation.capabilities == [
        "vm-actions-v1",
        "vm-async-commands-v1",
        "vm-reboot-v1",
        "vm-domain-observation-v1",
    ]


async def provisioning_app(tmp_path: Path) -> tuple[FastAPI, CommandJournal]:
    fake = AsyncLibvirtClient(AsyncFakeTransport())
    journal = CommandJournal(tmp_path / "operations")

    async def open_connection() -> AsyncLibvirtClient:
        return fake

    def make(client: AsyncLibvirtClient) -> CommandExecutor:
        provisioner = Provisioner(
            client, ProvisioningPolicy(frozenset(), frozenset()), ProvisioningArtifacts(ImageCache(tmp_path / "images"))
        )
        return CommandExecutor(client, journal, CommandPolicy(uuid4()), GuestHandlers(provisioner=provisioner))

    return create_app(open_connection, AgentComponents(executor_factory=make)), journal


async def test_a_provisioning_agent_accepts_only_verified_images_and_says_so(tmp_path: Path) -> None:
    app, journal = await provisioning_app(tmp_path)
    data = b"image bytes"
    digest = hashlib.sha256(data).hexdigest()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http,
    ):
        absent = await http.head(f"/v1/images/{digest}")
        wrong = await http.put(f"/v1/images/{'0' * 64}", content=data)
        unbounded = await http.put(f"/v1/images/{digest}", content=data, headers={"content-length": "0"})
        stored = await http.put(f"/v1/images/{digest}", content=data)
        present = await http.head(f"/v1/images/{digest}")
        malformed = await http.head("/v1/images/not-a-digest")
        observation = NodeObservation.model_validate_json((await http.get("/v1/observation")).content)

    journal.close()
    assert absent.status_code == 404
    assert wrong.status_code == 422
    assert unbounded.status_code == 413
    assert stored.status_code == 204
    assert (present.status_code, present.headers["x-image-bytes"]) == (200, str(len(data)))
    assert malformed.status_code == 400
    assert observation.capabilities == [
        "vm-actions-v1",
        "vm-async-commands-v1",
        "vm-reboot-v1",
        "vm-provision-v1",
        "vm-image-v1",
        "vm-domain-observation-v1",
    ]


async def test_an_agent_without_provisioning_has_no_image_routes(tmp_path: Path) -> None:
    node = uuid4()

    async def open_connection() -> AsyncLibvirtClient:
        return AsyncLibvirtClient(AsyncFakeTransport())

    app = create_app(
        open_connection,
        AgentComponents(
            executor_factory=lambda client: CommandExecutor(
                client, CommandJournal(tmp_path / "operations"), CommandPolicy(node)
            )
        ),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http,
    ):
        head = await http.head(f"/v1/images/{'a' * 64}")
        put = await http.put(f"/v1/images/{'a' * 64}", content=b"x")

    assert (head.status_code, put.status_code) == (404, 404)
