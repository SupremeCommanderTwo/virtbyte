"""
Browser media agent RPC, sharing the pinned WebSocket transport with consoles.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from websockets.asyncio.client import ClientConnection

from virtbyte_backend.integrations.agent.base import AgentAddress, AgentClientBase
from virtbyte_contracts.browser_media import MediaGrant

__all__ = ["MediaAgentMixin"]


class MediaAgentMixin(AgentClientBase):
    """
    Read-only virtual media transport to the host agent.
    """

    @asynccontextmanager
    async def browser_media(self, endpoint: str, *, pin: bytes, grant: MediaGrant) -> AsyncIterator[ClientConnection]:
        """
        Open a pinned media relay with the configured frame limit.

        :param endpoint: Agent origin.
        :param pin: Expected agent certificate fingerprint.
        :param grant: Transient media authorization.
        :yields: Authorized backend-to-agent WebSocket.
        """
        async with self._agent_channel(AgentAddress(endpoint, pin), grant) as channel:
            yield channel
