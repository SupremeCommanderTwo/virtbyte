"""
The console HTTP API: ask for a grant, then redeem it on a WebSocket.
"""

import logging
from contextlib import suppress
from dataclasses import dataclass
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, WebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState

from virtbyte_backend.db import Database
from virtbyte_backend.dependencies import (
    authenticate,
    csrf_binding,
    get_clock,
    get_console_relay,
    get_console_service,
    get_csrf,
    get_database,
    get_oidc,
    get_settings,
    require_csrf,
    require_vm_permission,
)
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.console_access import ConsoleCredentials
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.integrations.oidc import OidcProvider
from virtbyte_backend.models import ConsoleSession
from virtbyte_backend.schemas.console import ConsoleGranted
from virtbyte_backend.security.csrf import CsrfError, CsrfGuard
from virtbyte_backend.services.console import CONNECT_WINDOW, MAX_LIFETIME, ConsoleService, ConsoleTarget
from virtbyte_backend.services.console_relay import INTERNAL_ERROR, ConsoleRelay
from virtbyte_backend.services.identity import IdentityService
from virtbyte_backend.settings import BackendSettings
from virtbyte_contracts.console import DEFAULT_CONSOLE_PROTOCOL, DEFAULT_SCREEN, ConsoleProtocol

__all__ = ["router"]

POLICY_VIOLATION: Final[int] = 1008
SUBPROTOCOL: Final[str] = "binary"
COOKIE_PREFIX: Final[str] = "virtbyte_console_"

DEFAULT_CLOSE_REASON: Final = ""
logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["console"])


@dataclass(frozen=True, slots=True)
class ConsoleSessionRef:
    """
    Project-scoped console session identity from the socket URL.
    """

    project_id: UUID
    session_id: UUID


@dataclass(frozen=True, slots=True)
class SocketGate:
    """
    Who may open a console socket: the origin check and the sign-in.

    The relay outlives any request-scoped session, so signing in opens a short transaction of its own.
    """

    database: Database
    clock: Clock
    oidc: OidcProvider | None
    csrf: CsrfGuard
    local_require_login: bool = False

    async def admit(self, websocket: WebSocket) -> Principal | None:
        """
        Check the origin and sign the browser in.

        :param websocket: the browser's connection.
        :return: who is signed in, or ``None`` to refuse.
        """
        try:
            self.csrf.check_origin(websocket.headers.get("origin"))
            return await self.authenticate(websocket)
        except CsrfError, HTTPException:
            return None

    async def authenticate(self, websocket: WebSocket) -> Principal | None:
        """
        Authenticate the browser by its cookies.

        :param websocket: the browser's connection.
        :return: who is signed in, or ``None`` if nobody is.
        """
        try:
            async with self.database.transaction() as session:
                return await authenticate(
                    websocket,
                    self.oidc,
                    IdentityService(session, clock=self.clock),
                    local_require_login=self.local_require_login,
                )
        except HTTPException:
            return None


class WebSocketBrowser:
    """
    The relay's view of a Starlette WebSocket.
    """

    def __init__(self, websocket: WebSocket) -> None:
        """
        Wrap the connection.

        :param websocket: the browser's connection.
        """
        self._websocket = websocket

    async def accept(self) -> None:
        """
        Accept the upgrade, with the ``binary`` subprotocol if the browser offered it.
        """
        offered = self._websocket.scope.get("subprotocols", [])
        await self._websocket.accept(subprotocol=SUBPROTOCOL if SUBPROTOCOL in offered else None)

    async def receive_frame(self) -> bytes | None:
        """
        Wait for the next binary frame; ``None`` when the browser left or sent text.
        """
        message = await self._websocket.receive()
        return None if message["type"] == "websocket.disconnect" else message.get("bytes")

    async def send_frame(self, data: bytes) -> None:
        """
        Send one binary frame.

        :param data: the frame.
        """
        await self._websocket.send_bytes(data)

    async def send_status(self, data: str) -> None:
        """
        Send one validated text status frame.

        :param data: Serialized media status.
        """
        await self._websocket.send_text(data)

    async def close(self, code: int, reason: str = DEFAULT_CLOSE_REASON) -> None:
        """
        Close the connection if it is still open.

        :param code: the WebSocket close code.
        :param reason: a short explanation.
        """
        if self._websocket.application_state is WebSocketState.CONNECTED:
            with suppress(RuntimeError, WebSocketDisconnect):
                await self._websocket.close(code, reason[:120])

    async def refuse(self, reason: str) -> None:
        """
        End the connection with a reason, whether or not the upgrade was accepted.

        :param reason: why, safe to show.
        """
        if self._websocket.application_state is WebSocketState.CONNECTING:
            await self._websocket.close(POLICY_VIOLATION)
            return

        await self.close(INTERNAL_ERROR, reason)

    async def deny(self, code: int, reason: str) -> None:
        """
        Refuse the upgrade itself.

        :param code: the WebSocket close code.
        :param reason: a short explanation.
        """
        await self._websocket.close(code, reason)


# layout-parameters: FastAPI injects the five independent socket authentication dependencies.
def get_socket_gate(
    database: Annotated[Database, Depends(get_database)],
    clock: Annotated[Clock, Depends(get_clock)],
    oidc: Annotated[OidcProvider | None, Depends(get_oidc)],
    csrf: Annotated[CsrfGuard, Depends(get_csrf)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> SocketGate:
    """
    Gather what a console socket's sign-in needs.

    :param database: where sessions are stored.
    :param clock: the source of the current time.
    :param oidc: the OIDC client, or ``None`` in local mode.
    :param csrf: checks the browser's origin.
    :param settings: backend configuration.
    """
    return SocketGate(database, clock, oidc, csrf, local_require_login=settings.local_require_login)


@router.get(
    "/vms/{vm_id}/screenshot",
    responses={200: {"content": {"image/png": {}}}},
    dependencies=[Depends(require_vm_permission("vm.console", missing_as_forbidden=True))],
)
async def vm_screenshot(
    project_id: UUID,
    vm_id: UUID,
    console: Annotated[ConsoleService, Depends(get_console_service)],
    screen: Annotated[int, Query(ge=0, le=8)] = DEFAULT_SCREEN,
) -> Response:
    """
    Capture a live screen thumbnail for a running or paused VM; allowed for admins, VM owners, or ``vm.operate``.

    :param project_id: owning project UUID.
    :param vm_id: managed VM UUID.
    :param console: console service.
    :param screen: display screen index.
    :raises HTTPException: 403 for unauthorized callers, 404 or 409 as the VM and node demand.
    """
    data, media_type = await console.screenshot(project_id, vm_id, screen=screen)
    return Response(content=data, media_type=media_type, headers={"Cache-Control": "no-store"})


@router.post("/vms/{vm_id}/console", dependencies=[Depends(require_csrf)])
async def open_console(
    project_id: UUID,
    vm_id: UUID,
    response: Response,
    principal: Annotated[Principal, Depends(require_vm_permission("vm.console", missing_as_forbidden=True))],
    console: Annotated[ConsoleService, Depends(get_console_service)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
    oidc: Annotated[OidcProvider | None, Depends(get_oidc)],
    request: Request,
    protocol: Annotated[ConsoleProtocol, Query()] = DEFAULT_CONSOLE_PROTOCOL,
) -> ConsoleGranted:
    """
    Grant a console for a running or paused VM; allowed for admins, VM owners, or ``vm.operate``.

    :param project_id: the project.
    :param vm_id: the VM.
    :param response: the response, which gets the ticket cookie.
    :param principal: authenticated caller authorized for VM console access.
    :param console: the console service.
    :param settings: decides whether the ticket cookie is secure.
    :param oidc: the OIDC client, or ``None`` in local mode.
    :param request: the request, whose session cookie the grant is bound to.
    :param protocol: console transport protocol (``vnc``, ``spice`` or ``serial``).
    :raises HTTPException: 403 for unauthorized callers, 404 or 409 as the VM and node demand.
    """
    browser = csrf_binding(request, oidc) or ""
    granted = await console.grant(VmRef(project_id, vm_id), actor=principal.actor, browser=browser, protocol=protocol)

    session = granted.session
    path = f"/api/v1/projects/{project_id}/console-sessions/{session.id}"
    response.set_cookie(
        f"{COOKIE_PREFIX}{session.id}",
        granted.ticket,
        max_age=int(CONNECT_WINDOW.total_seconds()),
        path=path,
        httponly=True,
        samesite="strict",
        secure=settings.public_origin.startswith("https://"),
    )
    response.headers["Cache-Control"] = "no-store"
    return ConsoleGranted(
        session_id=session.id,
        protocol=protocol,
        stream_path=f"{path}/stream",
        connect_within_seconds=int(CONNECT_WINDOW.total_seconds()),
        max_seconds=int(MAX_LIFETIME.total_seconds()),
    )


@router.websocket("/console-sessions/{session_id}/stream")
async def stream(
    websocket: WebSocket,
    project_id: UUID,
    session_id: UUID,
    gate: Annotated[SocketGate, Depends(get_socket_gate)],
    relay: Annotated[ConsoleRelay, Depends(get_console_relay)],
) -> None:
    """
    Redeem a grant and relay the console until it ends.

    Everything is checked before the upgrade is accepted: the origin, who is signed in,
    that this browser holds the ticket, and that the grant is unused and unexpired.

    :param websocket: the browser's connection.
    :param project_id: the project in the URL.
    :param session_id: the session in the URL; it is not a credential.
    :param gate: checks the origin and signs the browser in.
    :param relay: opens console sessions and pumps frames.
    """
    admitted = await _admit(websocket, gate, relay, ConsoleSessionRef(project_id, session_id))
    if admitted is None:
        await websocket.close(POLICY_VIOLATION)
        return

    record, target = admitted
    await relay.serve(WebSocketBrowser(websocket), record, target, lambda: gate.authenticate(websocket))


async def _admit(
    websocket: WebSocket, gate: SocketGate, relay: ConsoleRelay, session: ConsoleSessionRef
) -> tuple[ConsoleSession, ConsoleTarget] | None:
    """
    Run every check that must pass before the upgrade is accepted.

    :param websocket: the browser's connection.
    :param gate: checks the origin and signs the browser in.
    :param relay: opens console sessions.
    :param session: project-scoped console session identity.
    :return: which session and where to relay, or ``None`` to refuse.
    """
    project_id, session_id = session.project_id, session.session_id
    principal = await gate.admit(websocket)
    ticket = websocket.cookies.get(f"{COOKIE_PREFIX}{session_id}")
    browser = csrf_binding(websocket, gate.oidc)
    if principal is None or not ticket:
        logger.warning(
            "console websocket refused pre-attach session=%s has_principal=%s has_ticket=%s origin=%s",
            session_id,
            principal is not None,
            bool(ticket),
            websocket.headers.get("origin"),
        )
        return None

    if browser is None:
        logger.warning("console websocket refused missing csrf binding session=%s", session_id)
        return None

    async with relay.console() as console:
        record = await console.attach(project_id, session_id, ConsoleCredentials(principal.actor, ticket, browser))

    if record is None:
        logger.warning("console websocket refused attach failed session=%s actor=%s", session_id, principal.actor)
        return None

    async with relay.console() as console:
        target = await console.target(record, principal)

    if isinstance(target, str):
        logger.warning("console websocket refused target=%s session=%s", target, session_id)
        await relay.close_session(record)
        return None

    return record, target
