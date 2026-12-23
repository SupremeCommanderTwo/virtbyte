"""
The console WebSocket: the backend's relay connects here, and the agent relays to the guest's VNC.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, WebSocket
from libvirtpy.client import AsyncLibvirtClient

from virtbyte_agent.dependencies import get_libvirt, require_console
from virtbyte_agent.services.console import ConsoleRelay
from virtbyte_agent.services.screenshot import capture_domain_screenshot
from virtbyte_contracts.agent import SCREENSHOT_PATH
from virtbyte_contracts.console import CONSOLE_PATH, DEFAULT_SCREEN

__all__ = ["router"]

router = APIRouter()


@router.get(f"{SCREENSHOT_PATH}/{{vm_uuid}}/screenshot")
async def get_screenshot(
    vm_uuid: UUID,
    _: Annotated[ConsoleRelay, Depends(require_console)],
    client: Annotated[AsyncLibvirtClient, Depends(get_libvirt)],
    screen: Annotated[int, Query(ge=0, le=8)] = DEFAULT_SCREEN,
) -> Response:
    """
    Capture a live framebuffer screenshot for a running guest on a console-enabled agent.

    :param vm_uuid: libvirt domain UUID.
    :param _: proves console access is enabled on this host agent.
    :param client: connected libvirt daemon client.
    :param screen: display screen index.
    """
    image_bytes, media_type = await capture_domain_screenshot(client, vm_uuid, screen=screen)
    return Response(content=image_bytes, media_type=media_type, headers={"Cache-Control": "no-store"})


@router.websocket(CONSOLE_PATH)
async def serve_console(websocket: WebSocket, relay: Annotated[ConsoleRelay, Depends(require_console)]) -> None:
    """
    Relay one guest console for the backend.

    :param websocket: the backend's connection.
    :param relay: the console relay.
    """
    await relay.serve(websocket)
