"""
The console relay between the backend and an agent.

``WebSocket`` ``CONSOLE_PATH``: the upgrade request carries nothing secret. After the
connection is up, the backend checks the agent's pinned certificate and only then sends
one text frame, a :class:`ConsoleGrant`. The agent answers with one text frame, a
:class:`ConsoleAnswer`; after an ``ok`` answer every frame in either direction is a
binary chunk of the guest's VNC (RFB) stream, which neither side interprets.
"""

from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "CAPABILITY_CONSOLE",
    "CONSOLE_PATH",
    "MAX_FRAME_BYTES",
    "MAX_SESSION_BYTES",
    "ConsoleAnswer",
    "ConsoleGrant",
    "ConsoleProtocol",
]

type ConsoleProtocol = Literal["vnc", "spice", "serial"]

CONSOLE_PATH: Final[str] = "/v1/console"

# Listed by an agent whose operator allowed VNC consoles.
CAPABILITY_CONSOLE: Final[str] = "vm-console-vnc-v1"

MAX_FRAME_BYTES: Final[int] = 64 << 10
MAX_SESSION_BYTES: Final[int] = 1 << 30

DEFAULT_CONSOLE_PROTOCOL: Final = "vnc"
DEFAULT_SCREEN: Final = 0


class ConsoleGrant(BaseModel):
    """
    Permission to relay one guest's console until ``expires_unix_ms``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    session_id: UUID
    node_id: UUID
    project_id: UUID
    vm_id: UUID
    libvirt_uuid: UUID
    generation: Annotated[int, Field(ge=1)]
    expires_unix_ms: Annotated[int, Field(gt=0)]
    protocol: ConsoleProtocol = "vnc"


class ConsoleAnswer(BaseModel):
    """
    The agent's verdict on a grant.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    error: Annotated[str, Field(max_length=256)] | None = None
