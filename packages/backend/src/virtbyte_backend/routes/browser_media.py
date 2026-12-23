"""
The browser media socket. All data travels through the authenticated control plane.
"""

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, WebSocket
from starlette.websockets import WebSocketDisconnect
from websockets.exceptions import WebSocketException

from virtbyte_backend.dependencies import csrf_binding, get_agent_client, get_policy, get_settings
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.integrations.agent import AgentClient
from virtbyte_backend.routes.console import SocketGate, WebSocketBrowser, get_socket_gate
from virtbyte_backend.security.csrf import CsrfError
from virtbyte_backend.services.browser_media import MediaAccess, MediaProxy, MediaRequest, MediaTarget
from virtbyte_backend.settings import BackendSettings
from virtbyte_contracts import VirtbyteError
from virtbyte_contracts.browser_media import MAX_MEDIA_SIZE, MediaStatus

__all__ = ["router"]

router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["browser media"])


# layout-parameters: Framework supplies the request identity, query values and security dependencies.
@router.websocket("/vms/{vm_id}/browser-iso")
async def browser_iso(
    websocket: WebSocket,
    project_id: UUID,
    vm_id: UUID,
    size_bytes: Annotated[int, Query(gt=0, le=MAX_MEDIA_SIZE, multiple_of=512)],
    generation: Annotated[int, Query(ge=1)],
    gate: Annotated[SocketGate, Depends(get_socket_gate)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
    policy: Annotated[FreshnessPolicy, Depends(get_policy)],
    agents: Annotated[AgentClient | None, Depends(get_agent_client)],
) -> None:
    """
    Mount a transient read-only browser ISO for a platform administrator.

    :param websocket: Same-origin browser connection.
    :param project_id: Owning project.
    :param vm_id: Managed VM.
    :param size_bytes: Selected file size.
    :param generation: Expected current intent.
    :param gate: Origin and sign-in gate.
    :param settings: Operator settings.
    :param policy: Agent freshness policy.
    :param agents: Pinned agent client, if configured.
    """
    principal = await gate.admit(websocket)
    if not settings.virtual_media_enabled or agents is None:
        await websocket.close(code=1008)
        return

    if principal is None or not principal.platform_admin:
        await websocket.close(code=1008)
        return

    browser = WebSocketBrowser(websocket)
    await browser.accept()
    if not await _verify_csrf(websocket, gate):
        await browser.close(1008, "browser media authorization failed")
        return

    access = MediaAccess(gate.database, policy, gate.clock, settings.virtual_media_session_seconds)
    request = MediaRequest(VmRef(project_id, vm_id), generation, size_bytes)
    proxy: MediaProxy = websocket.app.state.media_proxy

    try:
        target = await access.authorize(request, principal)
        await _relay(browser, proxy, agents, _AuthorizedMedia(access, target, gate, websocket))
    except (VirtbyteError, WebSocketException) as error:
        with suppress(RuntimeError, WebSocketDisconnect):
            await browser.send_status(MediaStatus(state="error", detail=str(error)[:256]).model_dump_json())
    except WebSocketDisconnect:
        pass
    finally:
        await browser.close(1000)


@dataclass(frozen=True, slots=True)
class _AuthorizedMedia:
    access: MediaAccess
    target: MediaTarget
    gate: SocketGate
    websocket: WebSocket

    async def check(self) -> bool:
        """
        Recheck identity and guest while the browser medium is attached.
        """
        principal = await self.gate.authenticate(self.websocket)
        try:
            return await self.access.still_allowed(self.target, principal)
        except VirtbyteError:
            return False


async def _relay(browser: WebSocketBrowser, proxy: MediaProxy, agents: AgentClient, media: _AuthorizedMedia) -> None:
    """
    Audit the session around the authenticated relay.

    :param browser: Admitted browser.
    :param proxy: Configured process-wide media proxy.
    :param agents: Backend-only mTLS client.
    :param media: Authorized target and identity.
    """
    await media.access.audit(media.target, "browser_iso.open")
    try:
        await proxy.serve(browser, media.target, agents, media.check)
    finally:
        await media.access.audit(media.target, "browser_iso.close")


async def _verify_csrf(websocket: WebSocket, gate: SocketGate) -> bool:
    """
    Require the existing session-bound CSRF proof before mounting media.

    :param websocket: Origin-checked connection.
    :param gate: Existing browser authentication and CSRF guard.
    """
    binding = csrf_binding(websocket, gate.oidc)
    if not binding:
        return False

    try:
        async with asyncio.timeout(5):
            token = await websocket.receive_text()

        if len(token) > 512:
            return False

        gate.csrf.verify(binding=binding, token=token, origin=websocket.headers.get("origin"))
    except CsrfError, TimeoutError, WebSocketDisconnect, KeyError:
        return False

    return True
