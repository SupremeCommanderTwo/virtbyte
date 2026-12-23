"""
Request and response models of the console API.
"""

from uuid import UUID

from pydantic import BaseModel

from virtbyte_contracts.console import ConsoleProtocol

__all__ = ["ConsoleGranted"]


class ConsoleGranted(BaseModel):
    """
    Where to connect, and for how long. The ticket is only in a cookie.
    """

    session_id: UUID
    protocol: ConsoleProtocol = "vnc"
    stream_path: str
    connect_within_seconds: int
    max_seconds: int
