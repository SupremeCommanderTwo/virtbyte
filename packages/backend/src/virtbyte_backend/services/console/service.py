"""
Console grant admission, redemption, re-validation, closing, and guest screenshot service.
"""

import hmac
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Final
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.console_access import ConsoleCredentials, ConsoleHashes, ConsoleRedemption, ConsoleWorker
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.resource_access import ResourcePermission, ResourceRef
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.errors import ConsoleRefusedError, ProjectForbiddenError, ProjectNotFoundError, VmNotFoundError
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import ConsoleSession, ManagedVm, Node
from virtbyte_backend.repositories.consoles import ConsoleRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.tasks import TaskRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.console.tokens import (
    ConsoleAgentPort,
    ConsoleTarget,
    Granted,
    hash_secret,
    sign_grant,
)
from virtbyte_backend.services.projects import ProjectService
from virtbyte_contracts.agent import CAPABILITY_CONSOLE_SERIAL, CAPABILITY_CONSOLE_SPICE
from virtbyte_contracts.commands import CommandKind
from virtbyte_contracts.console import CAPABILITY_CONSOLE, DEFAULT_CONSOLE_PROTOCOL, DEFAULT_SCREEN, ConsoleProtocol

__all__ = ["CONNECT_WINDOW", "MAX_LIFETIME", "ConsoleService"]

CONNECT_WINDOW = timedelta(seconds=30)
MAX_LIFETIME = timedelta(minutes=10)
MAX_SESSIONS_PER_NODE: Final[int] = 8
PRUNE_AFTER = timedelta(days=1)
PRUNE_BATCH: Final[int] = 100
WATCHED_STATES: Final[tuple[str, ...]] = ("running", "paused")
PROTOCOL_CAPABILITIES: dict[ConsoleProtocol, str] = {
    "vnc": CAPABILITY_CONSOLE,
    "spice": CAPABILITY_CONSOLE_SPICE,
    "serial": CAPABILITY_CONSOLE_SERIAL,
}


class ConsoleService:
    """
    Grants, redeems, re-checks and closes console sessions, and captures guest screenshots.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        worker: ConsoleWorker,
        *,
        agents: ConsoleAgentPort | None = None,
    ) -> None:
        """
        Create the service.

        :param session: the request's database session; the caller commits it.
        :param admission: node readiness checks.
        :param worker: replica identity, clock and optional signing key.
        :param agents: optional pinned mTLS client for agent screenshot capture.
        """
        self._consoles = ConsoleRepository(session)
        self._vms = ManagedVmRepository(session)
        self._nodes = NodeRepository(session)
        self._tasks = TaskRepository(session)
        self._projects = ProjectService(session)

        self._admission = admission
        self._clock = worker.clock
        self.process_id = worker.backend_id
        self._secret = worker.secret.encode("utf-8") if worker.secret else None
        self._agents = agents

    async def grant(
        self, vm_ref: VmRef, *, actor: str, browser: str, protocol: ConsoleProtocol = DEFAULT_CONSOLE_PROTOCOL
    ) -> Granted:
        """
        Create a grant for a running or paused guest on a console-capable node.
        :param vm_ref: project-scoped VM identity.

        :param actor: the audit label of who asks.
        :param browser: the browser's session cookie value, which the grant is bound to.
        :param protocol: console transport protocol (``vnc``, ``spice`` or ``serial``).
        :raises VmNotFoundError: if the VM is not in the project.
        :raises ConsoleRefusedError: if the guest, node or capacity does not allow it.
        """
        now = self._clock()
        ticket = secrets.token_urlsafe(32)
        vm = await self._vms.find(vm_ref.project_id, vm_ref.vm_id)
        if vm is None:
            raise VmNotFoundError(str(vm_ref.vm_id))

        if not vm.adopted or vm.deleted_at is not None:
            raise ConsoleRefusedError("the VM is not an active managed VM")

        if protocol == "serial" and vm.hardware.get("serial_console") is False:
            raise ConsoleRefusedError("the VM has no serial console configured; enable it in the VM hardware settings")

        capability = PROTOCOL_CAPABILITIES[protocol]
        node = await self._admission.ready_node(vm.node_id, CommandKind.CLAIM, capability)
        await self._require_watchable(vm)
        await self._make_room(node, now)

        session_id = uuid.uuid7()
        browser_hash = hash_secret(browser)
        ticket_hash = hash_secret(ticket)
        record = ConsoleSession(
            id=session_id,
            project_id=vm_ref.project_id,
            vm_id=vm.id,
            node_id=node.id,
            actor=actor,
            protocol=protocol,
            browser_hash=browser_hash,
            ticket_hash=ticket_hash,
            backend_id=self.process_id,
            generation=vm.generation,
            state="GRANTED",
            created_at=now,
            connect_before=now + CONNECT_WINDOW,
            expires_at=now + MAX_LIFETIME,
        )
        if self._secret is not None:
            record.grant_mac = sign_grant(self._secret, record)

        await self._consoles.add(record)
        self._event(record, "console.grant")
        return Granted(record, ticket)

    async def attach(
        self, project_id: UUID, session_id: UUID, credentials: ConsoleCredentials
    ) -> ConsoleSession | None:
        """
        Redeem a grant once for exactly the actor and browser it was made for.

        :param project_id: project in the URL.
        :param session_id: session identifier in the URL.
        :param credentials: actor, ticket and browser session cookie.
        """
        hashes = ConsoleHashes(credentials.actor, hash_secret(credentials.ticket), hash_secret(credentials.browser))
        redemption = ConsoleRedemption(self.process_id, self._clock(), self._secret is not None)
        redeemed = await self._consoles.redeem(project_id, session_id, hashes, redemption)
        if redeemed is None:
            return None

        if redeemed.backend_id != self.process_id and not self._verify_cross_process(redeemed):
            await self._consoles.close(redeemed.id)
            return None

        return redeemed

    async def target(
        self, record: ConsoleSession, principal: Principal, *, connected: ConsoleTarget | None = None
    ) -> ConsoleTarget | str:
        """
        Re-check everything that grants access and say where to relay.

        :param record: the active session.
        :param principal: the caller, freshly authenticated.
        :param connected: the established connection, if revalidating an open stream.
        :return: the target, or the reason access ended.
        """
        if not await self._can_access(record, principal):
            return "you no longer have access to this VM"

        if record.expires_at <= self._clock():
            return "the console session expired"

        stored = await self._consoles.get(record.id)
        vm = await self._vms.find(record.project_id, record.vm_id)
        node = await self._nodes.get(record.node_id)

        if stored is None or stored.state != "ACTIVE":
            return "the console session was closed"

        if vm is None or vm.deleted_at is not None:
            return "the VM changed"

        if not vm.adopted or vm.node_id != record.node_id:
            return "the VM changed"

        if connected is None and vm.generation != record.generation:
            return "the VM changed"

        protocol: ConsoleProtocol = "vnc"
        if record.protocol == "spice":
            protocol = "spice"
        elif record.protocol == "serial":
            protocol = "serial"

        capability = PROTOCOL_CAPABILITIES[protocol]
        if node is None or node.revoked:
            return "the node can no longer relay consoles"

        if capability not in node.capabilities:
            return "the node can no longer relay consoles"

        target = ConsoleTarget(
            node.endpoint, node.certificate_sha256, node.id, vm.libvirt_uuid, vm.generation, protocol=protocol
        )
        if connected is not None and not connected.same_connection(target):
            return "the console endpoint changed"

        return target

    async def close(self, record: ConsoleSession) -> None:
        """
        End a session and audit it; the audit carries no console content.

        :param record: the session.
        """
        if await self._consoles.close(record.id):
            self._event(record, "console.close")

    async def screenshot(self, project_id: UUID, vm_id: UUID, *, screen: int = DEFAULT_SCREEN) -> tuple[bytes, str]:
        """
        Capture a current PNG/image screenshot for a running or paused VM via its host agent.

        :param project_id: owning project UUID.
        :param vm_id: managed VM UUID.
        :param screen: display screen index (default ``0``).
        :raises VmNotFoundError: if the VM is not in the project.
        :raises ConsoleRefusedError: if the VM or node cannot serve screenshots.
        """
        vm = await self._vms.find(project_id, vm_id)
        if vm is None:
            raise VmNotFoundError(str(vm_id))

        if not vm.adopted or vm.deleted_at is not None:
            raise ConsoleRefusedError("the VM is not an active managed VM")

        node = await self._admission.ready_node(vm.node_id, CommandKind.CLAIM, CAPABILITY_CONSOLE)
        await self._require_watchable(vm)
        if self._agents is None:
            raise ConsoleRefusedError("backend has no agent client configured")

        try:
            return await self._agents.vm_screenshot(
                node.endpoint, pin=node.certificate_sha256, vm_uuid=vm.libvirt_uuid, screen=screen
            )
        except AgentError as error:
            raise ConsoleRefusedError(str(error)) from error

    async def _can_access(self, record: ConsoleSession, principal: Principal) -> bool:
        """
        Recheck the actor and the same resource-specific permission used to grant the console.

        :param record: The console session.
        :param principal: Freshly authenticated browser actor.
        :return: Whether the actor retains console permission on this VM.
        """
        if principal.actor != record.actor:
            return False

        resource = ResourceRef(record.project_id, "vm", record.vm_id)
        try:
            await self._projects.require_resource_permission(
                principal, resource, ResourcePermission("vm.console", missing_as_forbidden=True)
            )
        except ProjectForbiddenError, ProjectNotFoundError:
            return False

        return True

    def _verify_cross_process(self, record: ConsoleSession) -> bool:
        """
        Verify HMAC authenticity for a grant issued by a sibling backend worker.

        :param record: redeemed session record.
        """
        if self._secret is None or record.grant_mac is None:
            return False

        expected = sign_grant(self._secret, record)
        return hmac.compare_digest(record.grant_mac, expected)

    async def _require_watchable(self, vm: ManagedVm) -> None:
        """
        Require the last scan to show the guest running or paused.

        :param vm: the VM.
        :raises ConsoleRefusedError: if it is not.
        """
        if await self._vms.guest_state(vm) not in WATCHED_STATES:
            raise ConsoleRefusedError("the guest must be running or paused")

    async def _make_room(self, node: Node, now: datetime) -> None:
        """
        Drop old grants and refuse a node that already relays enough consoles.

        :param node: the node.
        :param now: the current time.
        :raises ConsoleRefusedError: if the node is at its limit.
        """
        await self._consoles.prune(now - PRUNE_AFTER, PRUNE_BATCH)
        if await self._consoles.open_on_node(node.id, now) >= MAX_SESSIONS_PER_NODE:
            raise ConsoleRefusedError("this host already has too many console sessions")

    def _event(self, record: ConsoleSession, action: str) -> None:
        """
        Add an audit event; it records who and which VM, never what was typed or seen.

        :param record: the session.
        :param action: what happened.
        """
        self._tasks.vm_event(
            VmRef(record.project_id, record.vm_id),
            audit=AuditContext(record.actor, f"console:{record.id}"),
            action=action,
            details={"session": str(record.id)},
        )
