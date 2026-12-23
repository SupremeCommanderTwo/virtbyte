"""
The agent-side browser ISO channel, accessible exclusively over mandatory mTLS.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, WebSocket

from virtbyte_agent.dependencies import get_browser_media
from virtbyte_agent.services.browser_media import BrowserMediaService
from virtbyte_contracts.browser_media import MEDIA_PATH

__all__ = ["router"]

router = APIRouter()


@router.websocket(MEDIA_PATH)
async def serve_browser_media(
    socket: WebSocket, media: Annotated[BrowserMediaService | None, Depends(get_browser_media)]
) -> None:
    """
    Serve a read-only transient media grant from the backend.

    :param socket: Backend-only mutual TLS socket.
    :param media: Enabled node-local media service.
    """
    if media is None:
        await socket.close(code=1008)
        return

    await media.serve(socket)
