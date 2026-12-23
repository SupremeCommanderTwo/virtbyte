"""
Relaying one console: browser frames to the agent and back, until access ends.

The route admits the browser and owns the socket; this module pumps bytes. It sees the browser only
through the ``Browser`` protocol, so nothing here depends on the web framework.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Final, Protocol

from websockets.asyncio.client import ClientConnection

from virtbyte_backend.db import Database
from virtbyte_backend.domain.console_access import ConsoleWorker
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.integrations.agent import AgentClient, AgentError
from virtbyte_backend.models import ConsoleSession
from virtbyte_backend.schemas.common import unix_ms
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.console import ConsoleService, ConsoleTarget
from virtbyte_contracts.console import MAX_FRAME_BYTES, MAX_SESSION_BYTES, ConsoleGrant

__all__ = ["Browser", "ConsoleRelay", "Reauthenticate"]

RECHECK_SECONDS: Final[float] = 5.0
MAX_RELAYS: Final[int] = 64
INTERNAL_ERROR: Final[int] = 1011
GOING_AWAY: Final[int] = 1001

DEFAULT_CLOSE_REASON: Final = ""

# Process-local, like the sessions themselves.
_slots = asyncio.Semaphore(MAX_RELAYS)


class Browser(Protocol):
    """
    The browser's end of a console connection, as the relay needs it.
    """

    async def accept(self) -> None:
        """
        Complete the upgrade; called once the agent connection is open.
        """

    async def receive_frame(self) -> bytes | None:
        """
        Wait for the next binary frame; ``None`` when the browser left or sent something else.
        """

    async def send_frame(self, data: bytes) -> None:
        """
        Send one binary frame.

        :param data: the frame.
        """

    async def close(self, code: int, reason: str = DEFAULT_CLOSE_REASON) -> None:
        """
        Close the connection if it is still open.

        :param code: the WebSocket close code.
        :param reason: a short explanation, safe to show.
        """

    async def refuse(self, reason: str) -> None:
        """
        End the connection with a reason, whether or not the upgrade was accepted.

        :param reason: why, safe to show.
        """

    async def deny(self, code: int, reason: str) -> None:
        """
        Refuse the upgrade itself.

        :param code: the WebSocket close code.
        :param reason: a short explanation.
        """


type Reauthenticate = Callable[[], Awaitable[Principal | None]]


class ConsoleRelay:
    """
    Opens console sessions, and relays an admitted one.

    A relay outlives any request-scoped session, so each database step opens a short transaction of its own.
    """

    def __init__(
        self,
        database: Database,
        policy: FreshnessPolicy,
        worker: ConsoleWorker,
        agents: AgentClient | None,
    ) -> None:
        """
        Create the relay.

        :param database: where console sessions are stored.
        :param policy: the freshness thresholds.
        :param worker: replica identity and clock.
        :param agents: the client for agents, if configured.
        """
        self._database = database
        self._policy = policy
        self._clock = worker.clock
        self._worker = worker
        self._agents = agents

    @asynccontextmanager
    async def console(self) -> AsyncIterator[ConsoleService]:
        """
        Open a console service in a transaction of its own.

        :yields: The console service bound to the active transaction.
        """
        async with self._database.transaction() as session:
            admission = Admission(session, self._policy, self._clock)
            yield ConsoleService(session, admission, self._worker)

    async def close_session(self, record: ConsoleSession) -> None:
        """
        End a console session.

        :param record: the session.
        """
        async with self.console() as console:
            await console.close(record)

    async def serve(
        self, browser: Browser, record: ConsoleSession, target: ConsoleTarget, reauthenticate: Reauthenticate
    ) -> None:
        """
        Relay an admitted session until it ends, then close it.

        :param browser: the browser's connection, not yet accepted.
        :param record: the active session.
        :param target: where the agent is.
        :param reauthenticate: who is signed in now, or ``None``; asked every few seconds.
        """
        if _slots.locked():
            await browser.deny(INTERNAL_ERROR, "too many consoles")
            return

        async with _slots:
            try:
                await self._connect(browser, record, target, reauthenticate)
            finally:
                await self.close_session(record)

    async def still_allowed(
        self, record: ConsoleSession, target: ConsoleTarget, reauthenticate: Reauthenticate
    ) -> bool:
        """
        Authenticate again and re-check the VM, node and grant.

        :param record: the active session.
        :param target: the pinned destination of the open connection.
        :param reauthenticate: who is signed in now, or ``None``.
        """
        principal = await reauthenticate()
        if principal is None:
            return False

        async with self.console() as console:
            current = await console.target(record, principal, connected=target)

        return not isinstance(current, str)

    async def _connect(
        self, browser: Browser, record: ConsoleSession, target: ConsoleTarget, reauthenticate: Reauthenticate
    ) -> None:
        """
        Connect to the agent, accept the browser, and relay until access ends.

        :param browser: the browser's connection.
        :param record: the active session.
        :param target: where the agent is.
        :param reauthenticate: who is signed in now, or ``None``.
        """
        if self._agents is None:
            await browser.deny(INTERNAL_ERROR, "no agent connection")
            return

        grant = ConsoleGrant(
            session_id=record.id,
            node_id=target.node_id,
            project_id=record.project_id,
            vm_id=record.vm_id,
            libvirt_uuid=target.libvirt_uuid,
            generation=target.vm_generation,
            protocol=target.protocol,
            expires_unix_ms=unix_ms(record.expires_at),
        )
        try:
            async with self._agents.console(target.endpoint, pin=target.pin, grant=grant) as channel:
                await browser.accept()
                await self._pump(browser, channel, lambda: self.still_allowed(record, target, reauthenticate))
        except AgentError as error:
            await browser.refuse(str(error))

    async def _pump(
        self, browser: Browser, channel: ClientConnection, check_access: Callable[[], Awaitable[bool]]
    ) -> None:
        """
        Copy frames both ways, and end when access is revoked or either side closes.

        :param browser: the browser's connection.
        :param channel: the connection to the agent.
        :param check_access: Revalidate access and the established destination.
        """
        total = 0

        async def to_agent() -> None:
            """
            Forward browser frames to the agent console.

            :return: None when forwarding or monitoring has finished.
            """
            nonlocal total
            # layout-while: Receive browser frames until EOF or the byte budget.
            while (data := await browser.receive_frame()) is not None:
                total += len(data)
                if len(data) > MAX_FRAME_BYTES or total > MAX_SESSION_BYTES:
                    return

                await channel.send(data)

        async def to_browser() -> None:
            """
            Forward guest output to the browser until disconnect or the session byte limit is reached.

            :return: None when forwarding or monitoring has finished.
            """
            nonlocal total
            async for frame in channel:
                if not isinstance(frame, bytes):
                    continue

                total += len(frame)
                if total > MAX_SESSION_BYTES:
                    return

                await browser.send_frame(frame)

        async def watch() -> None:
            """
            Monitor console lifetime and expiration.

            :return: None when the console is revoked.
            """
            # layout-while: Recheck console authorization until revocation or cancellation.
            while True:
                await asyncio.sleep(RECHECK_SECONDS)
                if not await check_access():
                    return

        tasks = [asyncio.create_task(job()) for job in (to_agent, to_browser, watch)]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()

            await asyncio.gather(*tasks, return_exceptions=True)
            await browser.close(GOING_AWAY)
