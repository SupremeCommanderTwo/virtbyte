"""
The backend's client of the agent, over real mutual TLS.
"""

import sqlite3
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, Response
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport
from tls_servers import serving

from virtbyte_agent.lifespan import AgentComponents
from virtbyte_agent.main import create_app
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy
from virtbyte_backend.integrations.agent import AgentClient, AgentError
from virtbyte_backend.integrations.agent.base import TlsIdentity
from virtbyte_contracts.commands import CommandKind, CommandRequest

type Started = Callable[[FastAPI], Awaitable[str]]


@pytest.fixture
async def running(pki: Path) -> AsyncIterator[Started]:
    stack = AsyncExitStack()

    async def start(app: FastAPI) -> str:
        return await stack.enter_async_context(
            serving(app, certificate=pki / "agent.crt", key=pki / "agent.key", client_ca=pki / "ca.crt")
        )

    async with stack:
        yield start


def agent_app() -> FastAPI:
    async def open_connection() -> AsyncLibvirtClient:
        return AsyncLibvirtClient(AsyncFakeTransport())

    return create_app(open_connection)


def pin_of(pki: Path, name: str = "agent") -> bytes:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes

    certificate = x509.load_pem_x509_certificate((pki / f"{name}.crt").read_bytes())
    return certificate.fingerprint(hashes.SHA256())


def client_for(pki: Path) -> AgentClient:
    return AgentClient(TlsIdentity(pki / "ca.crt", pki / "backend.crt", pki / "backend.key"))


async def test_an_observation_is_read_over_mtls_from_the_pinned_agent(pki: Path, running: Started) -> None:
    app = agent_app()
    url = await running(app)
    client = client_for(pki)

    try:
        observation = await client.observe(url, pin=pin_of(pki))
    finally:
        await client.aclose()

    assert observation.host is not None
    assert observation.host.logical_cpus >= 1


async def test_a_different_certificate_than_the_pin_is_refused(pki: Path, running: Started) -> None:
    app = agent_app()
    url = await running(app)
    client = client_for(pki)

    try:
        with pytest.raises(AgentError, match="does not match its pin"):
            await client.observe(url, pin=pin_of(pki, "enrollment"))
    finally:
        await client.aclose()


async def test_a_client_without_a_certificate_is_rejected(pki: Path, running: Started) -> None:
    app = agent_app()
    url = await running(app)
    context = ssl.create_default_context(cafile=str(pki / "ca.crt"))

    async with httpx.AsyncClient(verify=context) as client:
        with pytest.raises(httpx.HTTPError):
            await client.get(f"{url}/v1/observation")


async def test_an_agent_certificate_from_another_ca_is_rejected(pki: Path, tmp_path: Path, running: Started) -> None:
    import dev_pki

    foreign = tmp_path / "foreign"
    dev_pki.generate(foreign)
    app = agent_app()
    url = await running(app)
    client = AgentClient(TlsIdentity(foreign / "ca.crt", pki / "backend.crt", pki / "backend.key"))

    try:
        with pytest.raises(AgentError):
            await client.observe(url, pin=pin_of(pki))
    finally:
        await client.aclose()


async def test_an_unreachable_agent_raises_agent_error(pki: Path) -> None:
    client = client_for(pki)

    try:
        with pytest.raises(AgentError, match="request failed"):
            await client.observe("https://127.0.0.1:1", pin=b"x" * 32)
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (b"not json", "invalid observation"),
        (b'{"collected_at_unix_ms": 1}', "invalid observation"),
        (b"x" * ((4 << 20) + 1), "too large"),
    ],
)
async def test_an_invalid_or_oversized_answer_is_refused(
    pki: Path, running: Started, body: bytes, message: str
) -> None:
    app = FastAPI()

    @app.get("/v1/observation")
    async def observation() -> Response:
        return Response(body, media_type="application/json")

    url = await running(app)
    client = client_for(pki)

    try:
        with pytest.raises(AgentError, match=message):
            await client.observe(url, pin=pin_of(pki))
    finally:
        await client.aclose()


async def test_a_redirect_is_not_followed(pki: Path, running: Started) -> None:
    app = FastAPI()

    @app.get("/v1/observation")
    async def observation() -> Response:
        return Response(status_code=302, headers={"location": "https://127.0.0.1:1/"})

    url = await running(app)
    client = client_for(pki)

    try:
        with pytest.raises(AgentError):
            await client.observe(url, pin=pin_of(pki))
    finally:
        await client.aclose()


async def command_app(tmp_path: Path, node: UUID) -> tuple[FastAPI, UUID]:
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
    return app, UUID(str(domain.uuid))


def claim(node: UUID, guest: UUID) -> CommandRequest:
    return CommandRequest(
        command_id=uuid4(),
        kind=CommandKind.CLAIM,
        node_id=node,
        project_id=uuid4(),
        vm_id=uuid4(),
        libvirt_uuid=guest,
        generation=1,
        deadline_unix_ms=2_000_000_000_000,
    )


async def test_a_command_is_delivered_over_mtls_to_the_pinned_agent(
    pki: Path, tmp_path: Path, running: Started
) -> None:
    node = uuid4()
    app, guest = await command_app(tmp_path, node)
    url = await running(app)
    client = client_for(pki)

    try:
        answer = await client.command(url, pin=pin_of(pki), request=claim(node, guest))
    finally:
        await client.aclose()

    assert answer.outcome.value == "succeeded"


async def test_a_command_never_reaches_an_agent_with_another_certificate(
    pki: Path, tmp_path: Path, running: Started
) -> None:
    node = uuid4()
    app, guest = await command_app(tmp_path, node)
    url = await running(app)
    client = client_for(pki)

    try:
        with pytest.raises(AgentError, match="does not match its pin"):
            await client.command(url, pin=pin_of(pki, "enrollment"), request=claim(node, guest))
    finally:
        await client.aclose()
    recorded = sqlite3.connect(tmp_path / "operations" / "commands.sqlite")
    count = recorded.execute("SELECT count(*) FROM commands").fetchone()[0]
    recorded.close()

    assert count == 0


async def test_an_agent_without_commands_answers_404_as_an_agent_error(pki: Path, running: Started) -> None:
    app = agent_app()
    url = await running(app)
    client = client_for(pki)

    try:
        with pytest.raises(AgentError, match="404"):
            await client.command(url, pin=pin_of(pki), request=claim(uuid4(), uuid4()))
    finally:
        await client.aclose()


async def test_pin_rotation_closes_previous_client_pool(pki: Path, running: Started) -> None:
    app = agent_app()
    url = await running(app)
    client = client_for(pki)

    try:
        await client.observe(url, pin=pin_of(pki))
        _, first_pool = client._connections._clients[(url.rstrip("/"), "observe")]
        assert not bool(first_pool.is_closed)

        with pytest.raises(AgentError, match="does not match its pin"):
            await client.observe(url, pin=pin_of(pki, "enrollment"))

        assert first_pool.is_closed
        assert len(client._connections._clients) == 1
    finally:
        await client.aclose()


async def test_list_host_devices_encodes_capability_query_param(pki: Path, running: Started) -> None:
    seen_capabilities: list[str | None] = []
    app = FastAPI()

    @app.get("/v1/host-devices")
    async def list_devices(capability: str | None = None) -> list[dict[str, object]]:
        seen_capabilities.append(capability)
        return []

    url = await running(app)
    client = client_for(pki)

    try:
        result = await client.list_host_devices(url, pin=pin_of(pki), capability="pci&usb=1")
    finally:
        await client.aclose()

    assert result == []
    assert seen_capabilities == ["pci&usb=1"]


async def test_open_ova_export_stream_streams_chunks(pki: Path, running: Started) -> None:
    from virtbyte_contracts.agent import OVA_PATH

    export_id = uuid4()
    app = FastAPI()

    @app.get(f"{OVA_PATH}/{export_id}")
    async def download() -> Response:
        return Response(b"ova-part-1-ova-part-2", media_type="application/ovf")

    url = await running(app)
    client = client_for(pki)

    try:
        chunks = [
            chunk async for chunk in await client.open_ova_export_stream(url, pin=pin_of(pki), export_id=export_id)
        ]
        with pytest.raises(AgentError, match="OVA download failed"):
            await client.open_ova_export_stream(url, pin=pin_of(pki), export_id=uuid4())
    finally:
        await client.aclose()

    assert b"".join(chunks) == b"ova-part-1-ova-part-2"


async def test_vm_screenshot_downloads_png_and_raises_on_error(pki: Path, running: Started) -> None:
    from virtbyte_contracts.agent import SCREENSHOT_PATH

    vm_uuid = uuid4()
    seen_screens: list[int] = []
    app = FastAPI()

    @app.get(f"{SCREENSHOT_PATH}/{vm_uuid}/screenshot")
    async def screenshot(screen: int = 0) -> Response:
        seen_screens.append(screen)
        return Response(b"\x89PNG\r\n\x1a\npng-body", media_type="image/png")

    url = await running(app)
    client = client_for(pki)

    try:
        payload, media_type = await client.vm_screenshot(url, pin=pin_of(pki), vm_uuid=vm_uuid, screen=1)
        with pytest.raises(AgentError, match="screenshot request failed"):
            await client.vm_screenshot(url, pin=pin_of(pki), vm_uuid=uuid4())
    finally:
        await client.aclose()

    assert payload == b"\x89PNG\r\n\x1a\npng-body"
    assert media_type == "image/png"
    assert seen_screens == [1]


async def test_agent_events_feed_and_sse_stream_parse_events(pki: Path, running: Started) -> None:
    from fastapi.responses import StreamingResponse

    from virtbyte_contracts.agent import EVENTS_PATH, EVENTS_STREAM_PATH
    from virtbyte_contracts.events import HypervisorEvent, HypervisorEventFeed

    event_one = HypervisorEvent(
        seq=1,
        occurred_at_unix_ms=1000,
        source="domain",
        kind="lifecycle",
        lifecycle="started",
        detail=0,
        domain_uuid=uuid4(),
        domain_name="vm-stream",
    )
    app = FastAPI()

    @app.get(EVENTS_PATH, response_model=HypervisorEventFeed)
    async def feed(after_seq: int = 0, limit: int = 200) -> HypervisorEventFeed:
        _ = (after_seq, limit)
        return HypervisorEventFeed(events=[event_one], next_seq=1, dropped=0)

    @app.get(EVENTS_STREAM_PATH)
    async def stream(after_seq: int = 0) -> StreamingResponse:
        _ = after_seq

        async def _chunks() -> AsyncIterator[bytes]:
            yield b": keepalive\n\n"
            yield f"id: 1\nevent: hypervisor\ndata: {event_one.model_dump_json()}\n\n".encode()

        return StreamingResponse(_chunks(), media_type="text/event-stream")

    url = await running(app)
    client = client_for(pki)

    try:
        fetched = await client.events(url, pin=pin_of(pki))
        assert len(fetched.events) == 1 and fetched.events[0].domain_name == "vm-stream"

        async with client.stream_events(url, pin=pin_of(pki), after_seq=0) as events_iter:
            received = [item async for item in events_iter]

        assert received == [event_one]
    finally:
        await client.aclose()


async def test_command_uses_dedicated_command_timeout(pki: Path, running: Started) -> None:
    import asyncio

    from virtbyte_contracts.agent import COMMANDS_PATH, OBSERVATION_PATH
    from virtbyte_contracts.commands import CommandOutcome, CommandResponse
    from virtbyte_contracts.observation import VmRuntimeState

    app = FastAPI()

    @app.get(OBSERVATION_PATH)
    async def slow_observe() -> dict[str, object]:
        await asyncio.sleep(0.15)
        return {"collected_at_unix_ms": 1, "capabilities": []}

    @app.post(COMMANDS_PATH, response_model=CommandResponse)
    async def slow_command(body: CommandRequest) -> CommandResponse:
        await asyncio.sleep(0.15)
        return CommandResponse(
            command_id=body.command_id,
            outcome=CommandOutcome.SUCCEEDED,
            stage="stopped",
            observed_state=VmRuntimeState.STOPPED,
        )

    url = await running(app)
    client = AgentClient(
        TlsIdentity(pki / "ca.crt", pki / "backend.crt", pki / "backend.key"), timeout=0.05, command_timeout=1.0
    )
    req = CommandRequest(
        command_id=uuid4(),
        kind=CommandKind.SHUTDOWN,
        node_id=uuid4(),
        project_id=uuid4(),
        vm_id=uuid4(),
        libvirt_uuid=uuid4(),
        generation=1,
        deadline_unix_ms=9999999999999,
    )
    try:
        with pytest.raises(AgentError, match="did not respond in time"):
            await client.observe(url, pin=pin_of(pki))

        answered = await client.command(url, pin=pin_of(pki), request=req)
    finally:
        await client.aclose()

    assert answered.outcome is CommandOutcome.SUCCEEDED


@pytest.mark.parametrize(
    ("code", "payload", "message"),
    [
        (409, {"detail": "QEMU Guest Agent is not responding."}, "HTTP 409: QEMU Guest Agent is not responding."),
        (500, {"detail": "private traceback"}, "agent could not complete the operation (HTTP 500)"),
        (422, {"detail": [{"msg": "invalid value"}]}, "agent rejected the request (HTTP 422)"),
    ],
)
async def test_agent_rejection_uses_public_detail(
    pki: Path, running: Started, code: int, payload: dict[str, object], message: str
) -> None:
    from fastapi.responses import JSONResponse

    app = FastAPI()

    vm_id = uuid4()

    @app.get(f"/v1/vms/{vm_id}/guest-agent")
    async def inspect_guest() -> JSONResponse:
        return JSONResponse(payload, status_code=code)

    url = await running(app)
    client = client_for(pki)
    try:
        with pytest.raises(AgentError) as caught:
            await client.inspect_guest(url, pin=pin_of(pki), vm_uuid=vm_id)
    finally:
        await client.aclose()

    assert str(caught.value) == f"agent request failed: {message}"
    assert url not in str(caught.value)


async def test_async_command_execution_over_pinned_mtls(pki: Path, running: Started, tmp_path: Path) -> None:
    import time

    from virtbyte_backend.integrations.agent.base import AgentAddress
    from virtbyte_contracts.commands import CommandOutcome

    fake = AsyncLibvirtClient(AsyncFakeTransport())
    guest = await fake.define_domain(
        "<domain type='kvm'><name>async-guest</name><memory unit='MiB'>64</memory>"
        "<vcpu>1</vcpu><os><type>hvm</type></os></domain>"
    )
    node = uuid4()

    async def connection() -> AsyncLibvirtClient:
        return fake

    app = create_app(
        connection,
        AgentComponents(
            executor_factory=lambda client: CommandExecutor(
                client, CommandJournal(tmp_path / "operations"), CommandPolicy(node)
            )
        ),
    )
    url = await running(app)
    client = client_for(pki)
    address = AgentAddress(url, pin_of(pki))
    request = CommandRequest(
        command_id=uuid4(),
        kind=CommandKind.CLAIM,
        node_id=node,
        project_id=uuid4(),
        vm_id=uuid4(),
        libvirt_uuid=UUID(str(guest.uuid)),
        generation=1,
        deadline_unix_ms=int((time.time() + 60) * 1000),
    )
    try:
        accepted = await client.submit_command(address, request)
        assert accepted.command_id == request.command_id
        final = await client.command_status(address, request.command_id)
        assert final.response is not None and final.response.outcome is CommandOutcome.SUCCEEDED
        assert (await client.submit_command(address, request)).response == final.response
        with pytest.raises(AgentError, match="unknown"):
            await client.command_status(address, uuid4())

        await client.observe(url, pin=address.pin)
        observed = await client.observe_domain(address, request.libvirt_uuid)
        assert observed.uuid == request.libvirt_uuid and observed.name == "async-guest"
        assert len(client._connections._clients) == 2
    finally:
        await client.aclose()
