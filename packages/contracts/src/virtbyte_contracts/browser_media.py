"""
Read-only browser media grants and bounded range requests.
"""

import struct
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "CAPABILITY_BROWSER_ISO",
    "CAPABILITY_BROWSER_ISO_BOOT",
    "MAX_MEDIA_CHUNK",
    "MAX_MEDIA_SIZE",
    "MEDIA_PATH",
    "MediaGrant",
    "MediaRange",
    "MediaStatus",
]

CAPABILITY_BROWSER_ISO: Final = "vm-browser-iso-v1"
CAPABILITY_BROWSER_ISO_BOOT: Final = "vm-browser-iso-boot-v1"
MEDIA_PATH: Final = "/v1/browser-iso"
MAX_MEDIA_CHUNK: Final = 1 << 20
MAX_MEDIA_SIZE: Final = 64 << 30
_RANGE: Final = struct.Struct("!QI")


class MediaGrant(BaseModel):
    """
    Authority for one transient, read-only medium on a specific managed guest.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    session_id: UUID
    node_id: UUID
    project_id: UUID
    vm_id: UUID
    libvirt_uuid: UUID
    generation: Annotated[int, Field(ge=1)]
    expires_unix_ms: Annotated[int, Field(gt=0)]
    size_bytes: Annotated[int, Field(gt=0, le=MAX_MEDIA_SIZE, multiple_of=512)]
    staged: bool = Field(default=False, exclude_if=lambda value: not value)


class MediaStatus(BaseModel):
    """
    Agent status delivered to the browser over the authorized relay.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: Literal["staged", "mounted", "error"]
    session_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    detail: Annotated[str, Field(max_length=256)] = ""


class MediaRange(BaseModel):
    """
    A request for one bounded range in the user's selected ISO.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    offset: Annotated[int, Field(ge=0, le=MAX_MEDIA_SIZE)]
    length: Annotated[int, Field(gt=0, le=MAX_MEDIA_CHUNK)]

    def to_frame(self) -> bytes:
        """
        Encode the range as a fixed width network-order frame.
        """
        return _RANGE.pack(self.offset, self.length)

    @classmethod
    def from_frame(cls, frame: bytes, size: int) -> MediaRange:
        """
        Decode a bounded range, refusing reads outside the grant.

        :param frame: Binary range request.
        :param size: Size of the selected ISO.
        :raises ValueError: If the frame is malformed or the range exceeds the ISO.
        :return: Validated range.
        """
        if len(frame) != _RANGE.size:
            raise ValueError("invalid media range frame")

        offset, length = _RANGE.unpack(frame)
        result = cls(offset=offset, length=length)
        if result.offset + result.length > size:
            raise ValueError("media range exceeds ISO size")

        return result
