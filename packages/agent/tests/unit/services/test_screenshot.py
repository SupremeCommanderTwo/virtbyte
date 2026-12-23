"""
Agent screenshot capture and P6 PPM-to-PNG conversion tests.
"""

from collections.abc import AsyncIterator
from pathlib import Path
from types import TracebackType
from typing import cast
from uuid import uuid4

import httpx
import pytest
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport
from libvirtpy.rpc.errors import OperationInvalidError
from libvirtpy.rpc.stream import AsyncRemoteStream
from libvirtpy.xml.domain import Domain

from virtbyte_agent.lifespan import AgentComponents
from virtbyte_agent.main import create_app
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy
from virtbyte_agent.services.console import ConsoleRelay
from virtbyte_agent.services.screenshot import PNG_SIGNATURE, ppm_to_png

VALID_PPM = b"P6\n# QEMU frame\n2 2\n255\n" + b"\xff\x00\x00\x00\xff\x00\x00\x00\xff\xff\xff\xff"


class FakeStream:
    """
    Minimal async stream mimicking ``libvirtpy.rpc.stream.AsyncRemoteStream``.
    """

    def __init__(self, chunks: list[bytes], *, reply: str) -> None:
        self._chunks = list(chunks)
        self.reply = reply

    async def __aenter__(self) -> FakeStream:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None

    def __aiter__(self) -> AsyncIterator[bytes]:
        async def _iter() -> AsyncIterator[bytes]:
            for chunk in self._chunks:
                yield chunk

        return _iter()


def test_ppm_to_png_converts_p6_and_rejects_invalid_inputs() -> None:
    png = ppm_to_png(VALID_PPM)

    assert png.startswith(PNG_SIGNATURE)
    assert b"IHDR" in png and b"IDAT" in png and png.endswith(b"IEND\xaeB`\x82")

    for bad in (b"P3\n1 1\n255\n1 2 3", b"P6\n1 1\n65535\n\x00\x00\x00", b"P6\n2 2\n255\n\x00\x00"):
        with pytest.raises(ValueError):
            ppm_to_png(bad)


async def test_screenshot_endpoint_serves_png_and_enforces_state_and_capability(tmp_path: object) -> None:

    class ScreenshotLibvirt(AsyncLibvirtClient):
        def __init__(self) -> None:
            super().__init__(AsyncFakeTransport())
            self.stream_payload: tuple[list[bytes], str] = ([VALID_PPM[:12], VALID_PPM[12:]], "image/x-portable-pixmap")
            self.fail_stream = False

        async def take_domain_screenshot(self, domain: object, screen: int = 0, *, flags: int = 0) -> AsyncRemoteStream:
            _ = (domain, screen, flags)
            if self.fail_stream:
                raise OperationInvalidError("no display")
            chunks, reply = self.stream_payload
            return cast(AsyncRemoteStream, FakeStream(chunks, reply=reply))

    journal = CommandJournal(Path(str(tmp_path)) / "journal.db")
    node_id = uuid4()
    client = ScreenshotLibvirt()
    dom = await client.define_domain(
        Domain.from_xml(
            "<domain type='kvm'><name>vm-shot</name><memory unit='MiB'>256</memory>"
            "<vcpu>1</vcpu><os><type>hvm</type></os></domain>"
        )
    )

    async def client_factory() -> AsyncLibvirtClient:
        return client

    app = create_app(
        client_factory,
        AgentComponents(
            executor_factory=lambda c: CommandExecutor(c, journal, CommandPolicy(node_id)),
            console_factory=lambda lib, ex: ConsoleRelay(lib, ex.journal, node_id),
        ),
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http,
    ):
        stopped = await http.get(f"/v1/vms/{dom.uuid}/screenshot")
        assert stopped.status_code == 409

        await client.start_domain(dom.name)
        from_ppm = await http.get(f"/v1/vms/{dom.uuid}/screenshot")
        assert from_ppm.status_code == 200
        assert from_ppm.headers["content-type"] == "image/png"
        assert from_ppm.content.startswith(PNG_SIGNATURE)

        direct_png = ppm_to_png(VALID_PPM)
        client.stream_payload = ([direct_png], "image/png")
        from_png = await http.get(f"/v1/vms/{dom.uuid}/screenshot")
        assert from_png.status_code == 200 and from_png.content == direct_png

        client.fail_stream = True
        no_display = await http.get(f"/v1/vms/{dom.uuid}/screenshot")
        assert no_display.status_code == 409

        missing = await http.get(f"/v1/vms/{uuid4()}/screenshot")
        assert missing.status_code == 404

    disabled_app = create_app(client_factory, AgentComponents(console_factory=None))
    async with (
        disabled_app.router.lifespan_context(disabled_app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=disabled_app), base_url="http://agent") as http,
    ):
        disabled = await http.get(f"/v1/vms/{dom.uuid}/screenshot")
        assert disabled.status_code == 404
    journal.close()
