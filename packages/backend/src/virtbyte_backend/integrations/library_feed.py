"""
HTTPS catalog feed fetcher and verified item importer for Content Libraries.
"""

import hashlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated, Final, Literal, Protocol
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from virtbyte_backend.domain.libraries import validate_subscription_url
from virtbyte_backend.errors import ContentLibrarySyncError
from virtbyte_backend.integrations.image_store import ImageStore

__all__ = [
    "MAX_FEED_BYTES",
    "MAX_FEED_ITEMS",
    "FeedFetcher",
    "FeedManifest",
    "FeedManifestItem",
    "HttpxFeedFetcher",
    "RemoteArtifact",
    "download_and_verify_item",
    "fetch_feed_manifest",
]

MAX_FEED_BYTES: Final[int] = 1 << 20
MAX_FEED_ITEMS: Final[int] = 128
MAX_IMPORT_BYTES: Final[int] = 1 << 30
TIMEOUT_SECONDS: Final[float] = 15.0
CHUNK_SIZE: Final[int] = 256 * 1024


class FeedManifestItem(BaseModel):
    """
    One catalog item advertised by a subscribed content library JSON feed.
    """

    model_config = ConfigDict(extra="ignore")

    name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")]
    item_type: Literal["qcow2", "raw", "iso"] = "qcow2"
    version: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")] = "1.0"
    os_family: Annotated[str, StringConstraints(min_length=1, max_length=32)] | None = None
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    file_bytes: Annotated[int, Field(gt=0, le=MAX_IMPORT_BYTES)]
    virtual_bytes: Annotated[int, Field(gt=0, le=128 * (1 << 30))] | None = None
    source_url: str | None = None


class FeedManifest(BaseModel):
    """
    Remote JSON catalog manifest published by a Content Library feed server.
    """

    model_config = ConfigDict(extra="ignore")

    format_version: int = Field(default=1, ge=1, le=2)
    items: list[FeedManifestItem] = Field(default_factory=list, max_length=MAX_FEED_ITEMS)


class FeedFetcher(Protocol):
    """
    Pluggable HTTP feed & artifact fetcher used for sync and verified import.
    """

    async def get_bytes(self, url: str, *, max_bytes: int) -> bytes:
        """
        Fetch up to ``max_bytes`` from ``url``.

        :param url: validated HTTPS URL.
        :param max_bytes: hard upper size limit.
        :return: Up to ``max_bytes`` from ``url``.
        """


class HttpxFeedFetcher:
    """
    Default ``FeedFetcher`` backed by ``httpx.AsyncClient`` with strict size bounds.
    """

    async def get_bytes(self, url: str, *, max_bytes: int) -> bytes:
        """
        Download ``url`` into memory up to ``max_bytes``.

        :param url: validated HTTPS URL.
        :param max_bytes: hard response size cap.
        :raises ContentLibrarySyncError: if HTTP fails or exceeds ``max_bytes``.
        """
        validated = validate_subscription_url(url)
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
                response = await client.get(validated)
                response.raise_for_status()
                payload = response.content
        except httpx.HTTPError as error:
            raise ContentLibrarySyncError(f"failed to fetch feed {validated}: {error}") from error

        if len(payload) > max_bytes:
            raise ContentLibrarySyncError("remote payload exceeds allowed byte limit")

        return payload


async def fetch_feed_manifest(url: str, fetcher: FeedFetcher) -> FeedManifest:
    """
    Download and validate a ``FeedManifest`` from ``url``.

    :param url: subscription feed URL.
    :param fetcher: feed transport implementation.
    :raises ContentLibrarySyncError: if the manifest is malformed or unreachable.
    """
    raw = await fetcher.get_bytes(url, max_bytes=MAX_FEED_BYTES)
    try:
        manifest = FeedManifest.model_validate_json(raw)
    except ValidationError as error:
        raise ContentLibrarySyncError(f"invalid library feed manifest: {error}") from error

    for item in manifest.items:
        if item.source_url is not None:
            validate_subscription_url(item.source_url)

    return manifest


@dataclass(frozen=True, slots=True)
class RemoteArtifact:
    """
    Source URL and required size and digest advertised by a catalog.
    """

    source_url: str
    expected_sha256: str
    expected_bytes: int


async def download_and_verify_item(
    artifact: RemoteArtifact, fetcher: FeedFetcher, store: ImageStore, image_id: UUID
) -> tuple[str, str]:
    """
    Download a catalog artifact, verify its digest and length, and store it.

    :param artifact: expected remote artifact metadata.
    :param fetcher: feed transport implementation.
    :param store: image artifact storage backend.
    :param image_id: target image or ISO UUID.
    :return: source and artifact paths relative to the store.
    :raises ContentLibrarySyncError: on size or checksum mismatch.
    """
    payload = await fetcher.get_bytes(artifact.source_url, max_bytes=MAX_IMPORT_BYTES)
    if len(payload) != artifact.expected_bytes:
        raise ContentLibrarySyncError("downloaded item byte length does not match catalog metadata")

    actual = hashlib.sha256(payload).hexdigest()
    if actual != artifact.expected_sha256:
        raise ContentLibrarySyncError("downloaded item SHA-256 checksum verification failed")

    artifact_path = store.artifact_path(image_id, 0)

    async def _chunks() -> AsyncIterator[bytes]:
        """
        Yield the next item from the active stream.

        :yields: The next byte chunk of the stream.
        """
        for offset in range(0, len(payload), CHUNK_SIZE):
            yield payload[offset : offset + CHUNK_SIZE]

    upload = await store.receive(artifact_path, _chunks(), artifact.expected_bytes)
    if upload.sha256 != artifact.expected_sha256 or upload.size != artifact.expected_bytes:
        store.remove(artifact_path)
        raise ContentLibrarySyncError("downloaded item failed integrity verification")

    return artifact_path, artifact_path
