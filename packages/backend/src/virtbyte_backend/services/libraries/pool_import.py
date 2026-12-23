"""
Direct host agent libvirt pool ingestion helpers for Content Library items.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid7

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.images import ImageState
from virtbyte_backend.domain.storage_transfer import PoolDestination, ResourceAttribution
from virtbyte_backend.errors import ContentLibrarySyncError, NodeNotFoundError, NodeUnavailableError
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import ContentLibraryItem, ImageVersion, IsoImage
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.images import ImageRepository
from virtbyte_backend.repositories.isos import IsoRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.schemas.libraries import ContentLibraryItemView, LibraryImportResult
from virtbyte_backend.services.images.pool_media import require_storage_node, safe_image_volume_name
from virtbyte_backend.services.storage_ops.isos import safe_iso_volume_name
from virtbyte_contracts.storage import PoolUrlPullSpec, VolumeUploadResult

if TYPE_CHECKING:
    from virtbyte_backend.services.storage_ops.port import StorageAgentPort

__all__ = ["LibraryPoolImporter"]


class LibraryPoolImporter:
    """
    Materialize a content library item as a pool-backed image or ISO.
    """

    def __init__(self, session: AsyncSession, agents: StorageAgentPort | None) -> None:
        """
        Initialize direct pool imports.

        :param session: request database session.
        :param agents: optional mTLS agent client.
        """
        self._images = ImageRepository(session)
        self._storage_ops = IsoRepository(session)
        self._nodes = NodeRepository(session)
        self._audit = AuditRepository(session)

        self._agents = agents

    async def import_image(
        self, item: ContentLibraryItem, name: str, destination: PoolDestination, attribution: ResourceAttribution
    ) -> LibraryImportResult:
        """
        Pull a catalog boot image to a host pool and record its READY version.

        :param item: source catalog item.
        :param name: resulting image name.
        :param destination: host node, pool and optional volume name.
        :param attribution: actor and resource owner.
        """
        pulled = await self._pull(item, destination, destination.volume_name or safe_image_volume_name(name), "image")
        item.checksum_verified = True
        image_id = uuid7()

        image = ImageVersion(
            id=image_id,
            project_id=item.project_id,
            owner_user_id=attribution.owner_user_id,
            name=name,
            source_sha256=item.sha256,
            source_bytes=item.file_bytes,
            state=ImageState.READY.value,
            sha256=pulled.sha256,
            file_bytes=pulled.file_bytes,
            virtual_bytes=pulled.virtual_bytes or pulled.file_bytes,
            source_format=pulled.source_format,
            node_id=destination.node_id,
            pool_uuid=destination.pool_uuid,
            volume_name=pulled.volume.name,
        )
        await self._images.add(image)

        item.cached_image_id = image.id
        self._audit.identity_event(actor=attribution.actor, action="library.import_image", project_id=item.project_id)

        return LibraryImportResult(
            item=ContentLibraryItemView.of(item), target_kind="image", target_id=image.id, verified_download=True
        )

    async def import_iso(
        self, item: ContentLibraryItem, name: str, destination: PoolDestination, attribution: ResourceAttribution
    ) -> LibraryImportResult:
        """
        Pull a catalog ISO to a host pool and record its READY version.

        :param item: source catalog item.
        :param name: resulting ISO name.
        :param destination: host node, pool and optional volume name.
        :param attribution: actor and resource owner.
        """
        pulled = await self._pull(item, destination, destination.volume_name or safe_iso_volume_name(name), "iso")
        item.checksum_verified = True
        iso_id = uuid7()

        iso = IsoImage(
            id=iso_id,
            project_id=item.project_id,
            owner_user_id=attribution.owner_user_id,
            name=name,
            sha256=pulled.sha256,
            size_bytes=pulled.file_bytes,
            node_id=destination.node_id,
            pool_uuid=destination.pool_uuid,
            volume_name=pulled.volume.name,
            state="READY",
        )
        await self._storage_ops.add_iso(iso)

        item.cached_iso_id = iso.id
        self._audit.identity_event(actor=attribution.actor, action="library.import_iso", project_id=item.project_id)

        return LibraryImportResult(
            item=ContentLibraryItemView.of(item), target_kind="iso", target_id=iso.id, verified_download=True
        )

    async def _pull(
        self, item: ContentLibraryItem, destination: PoolDestination, volume_name: str, media_kind: str
    ) -> VolumeUploadResult:
        """
        Pull and verify catalog content through the host agent.

        :param item: source catalog item.
        :param destination: host and libvirt pool.
        :param volume_name: resolved destination volume filename.
        :param media_kind: image or iso.
        """
        if not item.source_url:
            raise ContentLibrarySyncError("pool download requires item source_url")

        if self._agents is None:
            raise ContentLibrarySyncError("pool download requires host agent connectivity")

        try:
            node = await require_storage_node(self._nodes, destination.node_id)
        except (NodeNotFoundError, NodeUnavailableError) as exc:
            raise ContentLibrarySyncError(str(exc)) from exc

        spec = PoolUrlPullSpec(
            source_url=item.source_url,
            volume_name=volume_name,
            media_kind="iso" if media_kind == "iso" else "image",
            expected_sha256=item.sha256,
            expected_bytes=item.file_bytes,
        )
        try:
            return await self._agents.pull_pool_volume_from_url(
                node.endpoint, pin=node.certificate_sha256, pool_uuid=destination.pool_uuid, spec=spec
            )
        except AgentError as exc:
            raise ContentLibrarySyncError(str(exc)) from exc
