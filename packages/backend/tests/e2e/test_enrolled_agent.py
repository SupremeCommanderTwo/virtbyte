"""
The whole path: invite, enroll an agent over pinned TLS, then poll it over mTLS.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pytest
from harness import LocalBackend, local_settings, running_local_backend
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport
from sqlalchemy import update
from tls_servers import free_port, serving

from virtbyte_agent.main import create_app as create_agent_app
from virtbyte_agent.security.state import load_identity
from virtbyte_agent.services.enrollment import EnrollmentFailedError, enroll
from virtbyte_backend.main import create_bootstrap_app
from virtbyte_backend.models import DEFAULT_CLUSTER_ID, Node

TOKEN_PATH = f"/api/v1/clusters/{DEFAULT_CLUSTER_ID}/enrollments"


@dataclass
class Site:
    """
    A backend with a live enrollment listener and the ports an agent will use.
    """

    backend: LocalBackend
    pki: Path
    state_dir: Path
    agent_port: int
    bootstrap_url: str

    async def invitation(self) -> dict[str, object]:
        response = await self.backend.post(TOKEN_PATH, {"name": "kvm1", "kind": "local"})
        assert response.status_code == 201
        body: dict[str, object] = response.json()
        return body

    async def enroll(self, invitation: dict[str, object], **overrides: str) -> UUID:
        outcome = await asyncio.to_thread(
            enroll,
            endpoint=overrides.get("endpoint", self.bootstrap_url),
            pin=overrides.get("pin", str(invitation["server_pin"])),
            state_dir=self.state_dir,
            token=str(invitation["token"]),
        )
        return UUID(outcome.node_id)


@pytest.fixture
async def site(database_url: str, pki: Path, tmp_path: Path) -> AsyncIterator[Site]:
    bootstrap_port, agent_port = free_port(), free_port()
    settings = local_settings(
        database_url,
        node_issuer_cert=pki / "issuer.crt",
        node_issuer_key=pki / "issuer.key",
        agent_client_ca=pki / "ca.crt",
        enrollment_cert=pki / "enrollment.crt",
        enrollment_key=pki / "enrollment.key",
        node_ca=pki / "ca.crt",
        agent_client_cert=pki / "backend.crt",
        agent_client_key=pki / "backend.key",
        enrollment_local_url=f"https://127.0.0.1:{bootstrap_port}",
        agent_local_url=f"https://127.0.0.1:{agent_port}",
    )
    async with AsyncExitStack() as stack:
        backend = await stack.enter_async_context(running_local_backend(settings))
        bootstrap = create_bootstrap_app(settings, clock=backend.clock)
        url = await stack.enter_async_context(
            serving(bootstrap, certificate=pki / "enrollment.crt", key=pki / "enrollment.key", port=bootstrap_port)
        )
        yield Site(backend, pki, tmp_path / "agent-state", agent_port, url)


async def start_agent(site: Site, stack: AsyncExitStack) -> None:
    identity = load_identity(site.state_dir)
    assert identity is not None

    async def open_connection() -> AsyncLibvirtClient:
        return AsyncLibvirtClient(AsyncFakeTransport())

    app = create_agent_app(open_connection)
    await stack.enter_async_context(
        serving(
            app, certificate=identity.certificate, key=identity.key, client_ca=identity.client_ca, port=site.agent_port
        )
    )
    # Release pooled TLS connections before stopping this agent instance.
    stack.push_async_callback(site.backend.services.agents.aclose)


async def test_an_enrolled_agent_is_polled_and_shown_online(site: Site) -> None:
    invitation = await site.invitation()
    node_id = await site.enroll(invitation)

    async with AsyncExitStack() as stack:
        await start_agent(site, stack)
        before = (await site.backend.browser.get(f"/api/v1/nodes/{node_id}")).json()
        await site.backend.services.collector.poll_once()
        after = (await site.backend.browser.get(f"/api/v1/nodes/{node_id}")).json()
        invitations = (await site.backend.browser.get(TOKEN_PATH)).json()

    assert after["connection_error"] is None, after["connection_error"]
    assert before["summary"]["status"] == "joining"
    assert after["summary"]["status"] == "degraded"  # the fake libvirt cannot answer
    assert after["summary"]["hostname"]
    assert after["host_stale"] is False
    assert after["hypervisor_error"]
    assert invitations["items"][0]["status"] == "degraded"
    assert after["endpoint"] == f"https://127.0.0.1:{site.agent_port}"


async def test_the_enrollment_files_are_private_and_the_token_is_not_stored(site: Site) -> None:
    invitation = await site.invitation()
    await site.enroll(invitation)

    names = {path.name for path in site.state_dir.iterdir()}
    contents = b"".join(p.read_bytes() for p in site.state_dir.iterdir() if p.is_file())

    assert {"key.pem", "csr.pem", "agent.crt", "client-ca.pem", "enrollment.json"} <= names
    assert str(invitation["token"]).encode() not in contents
    assert all((p.stat().st_mode & 0o077) == 0 for p in site.state_dir.iterdir())


async def test_a_wrong_pin_is_refused_before_the_token_is_sent(site: Site) -> None:
    invitation = await site.invitation()

    with pytest.raises(EnrollmentFailedError, match="does not match the pin"):
        await site.enroll(invitation, pin="sha256:" + "ab" * 32)

    listed = (await site.backend.browser.get(TOKEN_PATH)).json()
    assert listed["items"][0]["status"] == "ready"


async def test_an_interrupted_enrollment_resumes_with_the_same_key(site: Site) -> None:
    invitation = await site.invitation()

    with pytest.raises(EnrollmentFailedError, match="request failed"):
        await site.enroll(invitation, endpoint="https://127.0.0.1:1")
    key_before = (site.state_dir / "key.pem").read_bytes()

    with pytest.raises(Exception, match="another endpoint or pin"):
        await site.enroll(invitation)
    (site.state_dir / "target.json").unlink()
    node_id = await site.enroll(invitation)

    assert (site.state_dir / "key.pem").read_bytes() == key_before
    assert (await site.backend.services.nodes.get_node(node_id)).summary.name == "kvm1"


async def test_a_second_enrollment_into_the_same_directory_is_refused(site: Site) -> None:
    await site.enroll(await site.invitation())

    with pytest.raises(Exception, match="already enrolled"):
        await site.enroll(await site.invitation())


async def test_a_replaced_certificate_is_not_trusted(site: Site) -> None:
    node_id = await site.enroll(await site.invitation())

    async with AsyncExitStack() as stack:
        await start_agent(site, stack)
        async with site.backend.services.database.transaction() as session:
            await session.execute(update(Node).where(Node.id == node_id).values(certificate_sha256=b"\x00" * 32))
        await site.backend.services.collector.poll_once()
        detail = (await site.backend.browser.get(f"/api/v1/nodes/{node_id}")).json()

    assert "does not match its pin" in detail["connection_error"]
    assert detail["host"] is None
    assert detail["summary"]["status"] == "joining"


async def test_a_stopped_agent_ages_into_offline_and_recovers(site: Site) -> None:
    node_id = await site.enroll(await site.invitation())
    async with AsyncExitStack() as stack:
        await start_agent(site, stack)
        await site.backend.services.collector.poll_once()

    await site.backend.services.collector.poll_once()
    site.backend.clock.advance(timedelta(seconds=61))
    offline = (await site.backend.browser.get(f"/api/v1/nodes/{node_id}")).json()

    async with AsyncExitStack() as stack:
        await start_agent(site, stack)
        await site.backend.services.collector.poll_once()
        recovered = (await site.backend.browser.get(f"/api/v1/nodes/{node_id}")).json()

    assert offline["summary"]["status"] == "offline"
    assert offline["connection_error"]
    assert offline["host"] is not None
    assert recovered["summary"]["status"] == "degraded"
    assert recovered["connection_error"] is None
