"""
Authorize and proxy a browser-backed installation ISO without storing its contents.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Final, Protocol
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from websockets.asyncio.client import ClientConnection
from websockets.exceptions import WebSocketException

from virtbyte_backend.db import Database
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.compute import TaskStatus
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import ConsoleRefusedError
from virtbyte_backend.integrations.agent import AgentClient, AgentError
from virtbyte_backend.models import ManagedVm
from virtbyte_backend.repositories.tasks import TaskRepository
from virtbyte_backend.schemas.common import unix_ms
from virtbyte_backend.services.admission import Admission, require_current
from virtbyte_backend.services.management.guards import require_live
from virtbyte_backend.settings import BackendSettings
from virtbyte_contracts.browser_media import (
    CAPABILITY_BROWSER_ISO,
    CAPABILITY_BROWSER_ISO_BOOT,
    MAX_MEDIA_CHUNK,
    MediaGrant,
    MediaRange,
    MediaStatus,
)
from virtbyte_contracts.commands import CommandKind

__all__ = ["MediaAccess", "MediaBrowser", "MediaProxy", "MediaRequest", "MediaTarget", "Pacer"]

_MIB: Final = 1 << 20
_RECHECK_SECONDS: Final = 5
_CLOSE_REASON: Final = ""


@dataclass(frozen=True, slots=True)
class MediaRequest:
    """
    Size and VM intent supplied by the browser.
    """

    vm: VmRef
    generation: int
    size: int


@dataclass(frozen=True, slots=True)
class MediaTarget:
    """
    Agent identity and transient session authorization.
    """

    endpoint: str
    pin: bytes
    grant: MediaGrant
    actor: str


class MediaAccess:
    """
    Admission and periodic revalidation in independent short database transactions.
    """

    def __init__(self, database: Database, policy: FreshnessPolicy, clock: Clock, seconds: int) -> None:
        """
        Configure transient media authorization.

        :param database: Backend database for fresh VM checks.
        :param policy: Node freshness policy.
        :param clock: Backend clock.
        :param seconds: Maximum session lifetime.
        """
        self._database = database
        self._policy = policy
        self._clock = clock
        self._seconds = seconds

    async def authorize(self, request: MediaRequest, principal: Principal) -> MediaTarget:
        """
        Require platform administration and a current, idle managed guest with an empty ISO drive.

        :param request: Project, VM, observed intent and media size.
        :param principal: Freshly authenticated browser identity.
        :raises ConsoleRefusedError: If browser media cannot be attached.
        :return: Pin and grant for the backend-only connection.
        """
        if not principal.platform_admin:
            raise ConsoleRefusedError("browser ISO requires platform administrator access")

        async with self._database.transaction() as session:
            admission = Admission(session, self._policy, self._clock)
            return await self._target(admission, request, principal)

    async def still_allowed(self, target: MediaTarget, principal: Principal | None) -> bool:
        """
        Revalidate the actor, VM intent, node and pinned identity while data flows.

        :param target: Initially authorized media session.
        :param principal: Currently signed-in browser or None.
        :return: Whether to keep the media session open.
        """
        grant = target.grant
        if principal is None or principal.actor != target.actor:
            return False

        if unix_ms(self._clock()) >= grant.expires_unix_ms:
            return False

        if grant.staged:
            return await self._staged_still_allowed(target, principal)

        request = MediaRequest(VmRef(grant.project_id, grant.vm_id), grant.generation, grant.size_bytes)
        fresh = await self.authorize(request, principal)
        return fresh.grant.node_id == grant.node_id and fresh.endpoint == target.endpoint and fresh.pin == target.pin

    async def audit(self, target: MediaTarget, action: str) -> None:
        """
        Record opening and closing browser media without recording ISO contents.

        :param target: Admitted media session.
        :param action: Audit event name.
        """
        async with self._database.transaction() as session:
            TaskRepository(session).vm_event(
                VmRef(target.grant.project_id, target.grant.vm_id),
                audit=AuditContext(target.actor, f"browser-iso:{target.grant.session_id}"),
                action=action,
                details={"session": str(target.grant.session_id)},
            )

    async def _staged_still_allowed(self, target: MediaTarget, principal: Principal) -> bool:
        """
        Retain a stopped media session through only its explicitly associated start task.

        :param target: Staged media grant and approved node.
        :param principal: Current authenticated browser actor.
        :return: Whether the staged ISO and its start intent are still authorized.
        """
        if not principal.platform_admin:
            return False

        grant = target.grant
        async with self._database.transaction() as session:
            admission = Admission(session, self._policy, self._clock)
            vm = await admission.lock_vm(grant.project_id, grant.vm_id)
            require_live(vm)
            if vm.iso_image_id is not None or vm.node_id != grant.node_id:
                return False

            if vm.generation == grant.generation:
                await admission.require_idle(vm)
            elif not await self._matches_start(session, vm, grant):
                return False

            node = await admission.ready_node(vm.node_id, CommandKind.CONFIGURE, CAPABILITY_BROWSER_ISO_BOOT)
            return node.endpoint == target.endpoint and node.certificate_sha256 == target.pin

    @staticmethod
    async def _matches_start(session: AsyncSession, vm: ManagedVm, grant: MediaGrant) -> bool:
        """
        Allow the generation change belonging to the explicitly associated start.

        :param session: Current transaction.
        :param vm: Locked guest.
        :param grant: Staged media grant.
        """
        if vm.generation != grant.generation + 1:
            return False

        task = await TaskRepository(session).at_generation(vm.id, vm.generation)
        if task is None or task.kind != CommandKind.START.value:
            return False

        if task.command.get("browser_media_session_id") != str(grant.session_id):
            return False

        terminal_failure = task.status in (TaskStatus.FAILED.value, TaskStatus.SUPERSEDED.value)
        return not task.requires_operator and not terminal_failure

    async def _target(self, admission: Admission, request: MediaRequest, principal: Principal) -> MediaTarget:
        """
        Validate the VM and construct a transient, pinned agent grant.

        :param admission: Request-scoped admission service.
        :param request: Current VM and ISO size.
        :param principal: Authorized actor.
        """
        vm = await admission.lock_vm(request.vm.project_id, request.vm.vm_id)
        require_live(vm)
        require_current(vm, request.generation)

        await admission.require_idle(vm)
        state = await admission.guest_state(vm)
        if vm.iso_image_id is not None or state not in ("running", "paused", "stopped"):
            raise ConsoleRefusedError("browser ISO requires an empty CD-ROM and a stopped, running or paused VM")

        staged = state == "stopped"
        capability = CAPABILITY_BROWSER_ISO_BOOT if staged else CAPABILITY_BROWSER_ISO
        node = await admission.ready_node(vm.node_id, CommandKind.CONFIGURE, capability)
        grant = MediaGrant(
            session_id=uuid4(),
            project_id=vm.project_id,
            vm_id=vm.id,
            node_id=node.id,
            libvirt_uuid=vm.libvirt_uuid,
            generation=vm.generation,
            size_bytes=request.size,
            staged=staged,
            expires_unix_ms=unix_ms(self._clock() + timedelta(seconds=self._seconds)),
        )
        return MediaTarget(node.endpoint, node.certificate_sha256, grant, principal.actor)


class MediaBrowser(Protocol):
    """
    Browser socket operations needed by the relay.
    """

    async def receive_frame(self) -> bytes | None:
        """
        Read one binary response or return None on disconnect.
        """
        ...

    async def send_frame(self, data: bytes) -> None:
        """
        Send a bounded binary read request.

        :param data: Encoded range request.
        """
        ...

    async def send_status(self, data: str) -> None:
        """
        Send a validated media status message.

        :param data: Status JSON.
        """
        ...

    async def close(self, code: int, reason: str = _CLOSE_REASON) -> None:
        """
        Close the authorized browser stream.

        :param code: WebSocket close code.
        :param reason: Safe reason.
        """
        ...


class Pacer:
    """
    Reserve transmission time for a configured byte rate. No unbounded queue.
    """

    def __init__(self, rate: int) -> None:
        """
        Set the rate in bytes per second.

        :param rate: Positive byte rate.
        """
        self._rate = rate
        self._next = 0.0

    def reserve(self, size: int) -> float:
        """
        Reserve time for one bounded chunk on the current event loop.

        :param size: Number of bytes.
        :return: Seconds until this chunk may be sent.
        """
        now = time.monotonic()
        self._next = max(now, self._next) + size / self._rate
        return self._next - now


class MediaProxy:
    """
    Process-wide session slots and aggregate byte pacing, shared by every browser media stream.
    """

    def __init__(self, settings: BackendSettings) -> None:
        """
        Create process-local limits from operator configuration.

        :param settings: Backend configuration.
        """
        self._slots = asyncio.Semaphore(settings.virtual_media_max_sessions)
        self._total = Pacer(settings.virtual_media_total_rate_mib * _MIB)
        self._session_rate = settings.virtual_media_session_rate_mib * _MIB

    async def serve(
        self, browser: MediaBrowser, target: MediaTarget, agents: AgentClient, watch: Callable[[], Awaitable[bool]]
    ) -> None:
        """
        Open the authenticated agent connection and relay until either side closes or access expires.

        :param browser: Authorized browser.
        :param target: Node identity and transient grant.
        :param agents: Backend-only pinned client.
        :param watch: Reauthentication and VM validation callback.
        :raises AgentError: If the agent cannot relay the medium.
        """
        if self._slots.locked():
            raise AgentError("too many browser ISO sessions")

        async with self._slots, agents.browser_media(target.endpoint, pin=target.pin, grant=target.grant) as channel:
            await self._pump(browser, channel, target.grant.size_bytes, watch)

    async def _pump(
        self, browser: MediaBrowser, channel: ClientConnection, size: int, watch: Callable[[], Awaitable[bool]]
    ) -> None:
        """
        Pump bounded data and supervise access with cancellation on the first completed task.

        :param browser: Browser connection.
        :param channel: Agent connection.
        :param size: Approved ISO size.
        :param watch: Revalidation callback.
        """
        tasks = [
            asyncio.create_task(self._to_agent(browser, channel)),
            asyncio.create_task(self._to_browser(browser, channel, size)),
            asyncio.create_task(self._watch(watch)),
        ]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()

            await asyncio.gather(*tasks, return_exceptions=True)

    async def _to_agent(self, browser: MediaBrowser, channel: ClientConnection) -> None:
        """
        Throttle each frame before forwarding it, with no accumulation of ISO data.

        :param browser: Browser connection.
        :param channel: Agent connection.
        """
        rate = Pacer(self._session_rate)
        # layout-while: Open-ended browser transport ends on disconnect or cancellation.
        while (frame := await browser.receive_frame()) is not None:
            if not 0 < len(frame) <= MAX_MEDIA_CHUNK:
                raise AgentError("invalid browser ISO frame")

            await asyncio.sleep(max(rate.reserve(len(frame)), self._total.reserve(len(frame))))
            await channel.send(frame)

    @staticmethod
    async def _to_browser(browser: MediaBrowser, channel: ClientConnection, size: int) -> None:
        """
        Forward only validated range requests and agent media status messages.

        :param browser: Browser connection.
        :param channel: Agent connection.
        :param size: Approved file size.
        """
        try:
            async for frame in channel:
                if isinstance(frame, bytes):
                    MediaRange.from_frame(frame, size)
                    await browser.send_frame(frame)
                else:
                    await browser.send_status(MediaStatus.model_validate_json(frame).model_dump_json())
        except (ValueError, ValidationError, WebSocketException) as error:
            raise AgentError("invalid or disconnected agent media channel") from error

    @staticmethod
    async def _watch(watch: Callable[[], Awaitable[bool]]) -> None:
        """
        Return when the signed-in actor, guest or agent no longer qualifies.

        :param watch: Revalidation operation.
        """
        # layout-while: Authorization is monitored until the stream ends or access changes.
        while True:
            await asyncio.sleep(_RECHECK_SECONDS)
            if not await watch():
                return
