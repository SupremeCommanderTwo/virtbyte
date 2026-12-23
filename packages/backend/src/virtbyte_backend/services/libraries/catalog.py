"""
Subscribed feed synchronization and project Image/ISO import helpers for Content Libraries.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid7

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.images import ImageState
from virtbyte_backend.domain.storage_transfer import PoolDestination, ResourceAttribution
from virtbyte_backend.errors import (
    ContentLibraryItemNotFoundError,
    ContentLibraryNotFoundError,
    ContentLibrarySyncError,
)
from virtbyte_backend.integrations.library_feed import (
    FeedFetcher,
    FeedManifestItem,
    RemoteArtifact,
    download_and_verify_item,
    fetch_feed_manifest,
)
from virtbyte_backend.models import ContentLibrary, ContentLibraryItem, ImageVersion, IsoImage
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.images import ImageRepository
from virtbyte_backend.repositories.isos import IsoRepository
from virtbyte_backend.repositories.libraries import LibraryRepository
from virtbyte_backend.schemas.libraries import (
    ContentLibraryItemView,
    ContentLibrarySyncRequest,
    ContentLibrarySyncResult,
    ContentLibraryView,
    LibraryImportRequest,
    LibraryImportResult,
)
from virtbyte_backend.services.libraries.pool_import import LibraryPoolImporter
from virtbyte_backend.services.storage_ops.port import StorageRuntime

if TYPE_CHECKING:
    pass

__all__ = ["CatalogSyncAndImport", "LibraryImportPlan", "LibraryItemRef"]


@dataclass(frozen=True, slots=True)
class LibraryImportPlan:
    """
    Resolved target name, download choice and optional host pool for a catalog item.
    """

    name: str
    download: bool
    destination: PoolDestination | None


@dataclass(frozen=True, slots=True)
class LibraryItemRef:
    """
    Catalog item identity within a project and library.
    """

    project_id: UUID
    library_id: UUID
    item_id: UUID


class CatalogSyncAndImport:
    """
    Handles subscribed JSON feed synchronization and item materialization to Images/ISOs.
    """

    def __init__(
        self,
        session: AsyncSession,
        runtime: StorageRuntime,
        fetcher: FeedFetcher,
    ) -> None:
        """
        Initialise catalog synchronization and import coordinator.

        :param session: shared request database session.
        :param runtime: clock and available storage resources.
        :param fetcher: feed HTTP transport.
        """
        self._libraries = LibraryRepository(session)
        self._images = ImageRepository(session)
        self._storage_ops = IsoRepository(session)
        self._audit = AuditRepository(session)

        self._clock = runtime.clock
        self._store = runtime.store
        self._fetcher = fetcher
        self._pool_importer = LibraryPoolImporter(session, runtime.agents)

    async def sync_library(
        self,
        project_id: UUID,
        library_id: UUID,
        body: ContentLibrarySyncRequest | None,
        *,
        actor: str,
    ) -> ContentLibrarySyncResult:
        """
        Synchronize catalog entries from a subscribed HTTPS feed or inline manifest payload.

        :param project_id: owning project UUID.
        :param library_id: target library UUID.
        :param body: optional inline manifest items for air-gapped sync.
        :param actor: acting operator audit label.
        """
        library = await self._libraries.lock_library(project_id, library_id)
        if library is None:
            raise ContentLibraryNotFoundError(str(library_id))

        feed_items = await self._resolve_feed_items(library, body)
        added = 0
        updated = 0
        now = self._clock()
        for entry in feed_items:
            was_added = await self._upsert_feed_item(library, entry, now)
            added += int(was_added)
            updated += int(not was_added)

        library.sync_status = "synced"
        library.sync_error = None
        library.last_synced_at = now
        self._audit.identity_event(actor=actor, action="library.sync", project_id=project_id)

        total = len(await self._libraries.list_items(project_id, library_id))
        return ContentLibrarySyncResult(
            library=ContentLibraryView.of(library, item_count=total),
            added_count=added,
            updated_count=updated,
        )

    async def import_item(
        self,
        item_ref: LibraryItemRef,
        body: LibraryImportRequest,
        *,
        attribution: ResourceAttribution,
    ) -> LibraryImportResult:
        """
        Materialize a Content Library entry into a project READY image or ISO record.

        :param item_ref: project, library and item identity.
        :param attribution: acting principal and intended resource owner.
        :param body: target naming and download options.
        """
        project_id, library_id, item_id = item_ref.project_id, item_ref.library_id, item_ref.item_id
        library = await self._libraries.get_library(project_id, library_id)
        item = await self._libraries.get_item(project_id, library_id, item_id)
        if library is None or item is None:
            raise ContentLibraryItemNotFoundError(str(item_id))

        target_name = body.target_name or f"{item.name}-{item.version}"[:128]
        destination = None
        if body.node_id is not None and body.pool_uuid is not None:
            destination = PoolDestination(body.node_id, body.pool_uuid, body.volume_name)

        plan = LibraryImportPlan(target_name, body.download_from_source, destination)
        if item.item_type == "iso":
            return await self._import_as_iso(library, item, plan, attribution)

        return await self._import_as_image(library, item, plan, attribution)

    async def _resolve_feed_items(
        self, library: ContentLibrary, body: ContentLibrarySyncRequest | None
    ) -> list[FeedManifestItem]:
        """
        Resolve catalog items from inline request body or subscribed HTTPS feed.

        :param library: content library row.
        :param body: optional inline manifest request.
        :return: Catalog items from inline request body or subscribed HTTPS feed.
        """
        if body is not None and body.items is not None:
            return [FeedManifestItem.model_validate(item.model_dump()) for item in body.items]

        if library.library_type != "subscribed" or not library.subscription_url:
            raise ContentLibrarySyncError("library has no subscription feed URL and no inline manifest was provided")

        try:
            manifest = await fetch_feed_manifest(library.subscription_url, self._fetcher)
        except ContentLibrarySyncError as error:
            library.sync_status = "failed"
            library.sync_error = str(error)[:256]
            raise

        return manifest.items

    async def _upsert_feed_item(self, library: ContentLibrary, entry: FeedManifestItem, now: datetime) -> bool:
        """
        Insert or update a catalog item keyed by ``(library_id, name, version)``.

        :param library: parent content library.
        :param entry: validated feed item.
        :param now: sync timestamp.
        """
        existing = await self._libraries.find_item_by_version(library.id, entry.name, entry.version)
        if existing is None:
            await self._libraries.add_item(
                ContentLibraryItem(
                    library_id=library.id,
                    project_id=library.project_id,
                    name=entry.name,
                    item_type=entry.item_type,
                    version=entry.version,
                    os_family=entry.os_family,
                    sha256=entry.sha256,
                    file_bytes=entry.file_bytes,
                    virtual_bytes=entry.virtual_bytes,
                    source_url=entry.source_url,
                )
            )
            return True

        existing.item_type = entry.item_type
        existing.os_family = entry.os_family
        existing.sha256 = entry.sha256
        existing.file_bytes = entry.file_bytes

        existing.virtual_bytes = entry.virtual_bytes
        existing.source_url = entry.source_url
        existing.updated_at = now
        return False

    async def _import_as_image(
        self,
        library: ContentLibrary,
        item: ContentLibraryItem,
        plan: LibraryImportPlan,
        attribution: ResourceAttribution,
    ) -> LibraryImportResult:
        """
        Register a READY image from the catalog entry.

        :param library: parent content library.
        :param item: source catalog entry.
        :param plan: resolved import target and download choice.
        :param attribution: actor and resource owner.
        """
        if plan.destination is not None:
            return await self._pool_importer.import_image(item, plan.name, plan.destination, attribution)

        image_id = uuid7()
        source_path: str | None = None
        artifact_path = f"libraries/{library.id}/{item.id}-{image_id}.{item.item_type}"
        verified = False
        if plan.download:
            if not item.source_url or self._store is None:
                raise ContentLibrarySyncError("downloading library item requires source_url and image store")

            source_path, artifact_path = await download_and_verify_item(
                RemoteArtifact(item.source_url, item.sha256, item.file_bytes), self._fetcher, self._store, image_id
            )
            verified = True
            item.checksum_verified = True

        source_format = "raw" if item.item_type == "raw" else "qcow2"
        image = ImageVersion(
            id=image_id,
            project_id=library.project_id,
            owner_user_id=attribution.owner_user_id,
            name=plan.name,
            source_sha256=item.sha256,
            source_bytes=item.file_bytes,
            state=ImageState.READY.value,
            source_path=source_path,
            artifact_path=artifact_path,
            sha256=item.sha256,
            file_bytes=item.file_bytes,
            virtual_bytes=item.virtual_bytes or item.file_bytes,
            source_format=source_format,
        )
        await self._images.add(image)
        item.cached_image_id = image.id
        self._audit.identity_event(
            actor=attribution.actor, action="library.import_image", project_id=library.project_id
        )

        return LibraryImportResult(
            item=ContentLibraryItemView.of(item), target_kind="image", target_id=image.id, verified_download=verified
        )

    async def _import_as_iso(
        self,
        library: ContentLibrary,
        item: ContentLibraryItem,
        plan: LibraryImportPlan,
        attribution: ResourceAttribution,
    ) -> LibraryImportResult:
        """
        Register a READY iso from the catalog entry.

        :param library: parent content library.
        :param item: source catalog entry.
        :param plan: resolved import target and download choice.
        :param attribution: actor and resource owner.
        """
        if plan.destination is not None:
            return await self._pool_importer.import_iso(item, plan.name, plan.destination, attribution)

        if plan.download:
            raise ContentLibrarySyncError("downloading an ISO library item requires target node_id and pool_uuid")

        iso_id = uuid7()
        iso = IsoImage(
            id=iso_id,
            project_id=library.project_id,
            owner_user_id=attribution.owner_user_id,
            name=plan.name,
            sha256=item.sha256,
            size_bytes=item.file_bytes,
            artifact_path=f"libraries/{library.id}/{item.id}-{iso_id}.iso",
            state="READY",
        )
        await self._storage_ops.add_iso(iso)
        item.cached_iso_id = iso.id
        self._audit.identity_event(actor=attribution.actor, action="library.import_iso", project_id=library.project_id)

        return LibraryImportResult(
            item=ContentLibraryItemView.of(item), target_kind="iso", target_id=iso.id, verified_download=False
        )
