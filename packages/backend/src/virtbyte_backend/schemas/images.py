"""
Request and response models of the images API.
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.domain.images import ImageState
from virtbyte_backend.models import ImageVersion
from virtbyte_backend.schemas.common import ResourceName, unix_ms
from virtbyte_backend.schemas.pagination import ForwardPage, Identified
from virtbyte_contracts.storage import SAFE_VOLUME_NAME

__all__ = ["ImagePage", "ImageReserve", "ImageUrlPullRequest", "ImageView"]


class ImageView(Identified):
    """
    An image version; it never exposes a storage path.
    """

    name: str
    state: ImageState
    source_sha256: str
    source_bytes: int
    # The normalized artifact, once READY.
    sha256: str | None
    file_bytes: int | None
    virtual_bytes: int | None
    source_format: str | None
    error_code: str | None
    node_id: UUID | None = None
    pool_uuid: UUID | None = None
    volume_name: str | None = None
    storage_kind: Literal["libvirt_pool", "backend_store"] = "backend_store"
    created_at_unix_ms: int

    @classmethod
    def of(cls, image: ImageVersion) -> ImageView:
        """
        Build the API view of a version.

        :param image: the version.
        :return: The API view of a version.
        """
        kind: Literal["libvirt_pool", "backend_store"] = (
            "libvirt_pool" if image.pool_uuid is not None and image.volume_name is not None else "backend_store"
        )
        return cls(
            id=image.id,
            name=image.name,
            state=ImageState(image.state),
            source_sha256=image.source_sha256,
            source_bytes=image.source_bytes,
            sha256=image.sha256,
            file_bytes=image.file_bytes,
            virtual_bytes=image.virtual_bytes,
            source_format=image.source_format,
            error_code=image.error_code,
            node_id=image.node_id,
            pool_uuid=image.pool_uuid,
            volume_name=image.volume_name,
            storage_kind=kind,
            created_at_unix_ms=unix_ms(image.created_at),
        )


class ImagePage(ForwardPage[ImageView]):
    """
    A page of image versions.
    """


class ImageReserve(BaseModel):
    """
    The bytes an upload will deliver.
    """

    model_config = ConfigDict(extra="forbid")

    name: ResourceName
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    file_bytes: int = Field(gt=0, le=1 << 30)
    node_id: UUID | None = None
    pool_uuid: UUID | None = None
    volume_name: SAFE_VOLUME_NAME | None = None


class ImageUrlPullRequest(BaseModel):
    """
    Instruct a host agent to download an HTTP(S) boot image straight into a libvirt pool.
    """

    model_config = ConfigDict(extra="forbid")

    name: ResourceName
    source_url: str = Field(min_length=8, max_length=2048)
    node_id: UUID
    pool_uuid: UUID
    volume_name: SAFE_VOLUME_NAME | None = None
    expected_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    expected_bytes: int | None = Field(default=None, gt=0)
