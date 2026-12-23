"""
Facade service coordinating Content Libraries and OS Customization Specifications.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.libraries import validate_subscription_url
from virtbyte_backend.domain.storage_transfer import ResourceAttribution
from virtbyte_backend.errors import (
    ContentLibraryConflictError,
    ContentLibraryItemNotFoundError,
    ContentLibraryNotFoundError,
    DuplicateError,
    ProjectMissingError,
)
from virtbyte_backend.integrations.library_feed import FeedFetcher, HttpxFeedFetcher
from virtbyte_backend.models import ContentLibrary, ContentLibraryItem
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.libraries import LibraryRepository
from virtbyte_backend.repositories.projects import ProjectRepository
from virtbyte_backend.schemas.libraries import (
    ContentLibraryCreate,
    ContentLibraryItemCreate,
    ContentLibraryItemView,
    ContentLibrarySyncRequest,
    ContentLibrarySyncResult,
    ContentLibraryView,
    CustomizationSpecCreate,
    CustomizationSpecUpdate,
    CustomizationSpecView,
    LibraryImportRequest,
    LibraryImportResult,
)
from virtbyte_backend.services.libraries.catalog import CatalogSyncAndImport, LibraryItemRef
from virtbyte_backend.services.libraries.customization import CustomizationSpecManager
from virtbyte_backend.services.storage_ops.port import StorageRuntime
from virtbyte_contracts.commands import CloudInitSpec

if TYPE_CHECKING:
    pass

__all__ = ["LibraryService"]


class LibraryService:
    """
    Manages vSphere-style Content Libraries and reusable OS Customization Specifications.
    """

    def __init__(
        self,
        session: AsyncSession,
        runtime: StorageRuntime,
        feed_fetcher: FeedFetcher | None = None,
    ) -> None:
        """
        Create the library facade service.

        :param session: request database session.
        :param runtime: clock and available storage resources.
        :param feed_fetcher: optional HTTP feed fetcher.
        """
        libraries = LibraryRepository(session)
        projects = ProjectRepository(session)
        audit = AuditRepository(session)
        fetcher = feed_fetcher or HttpxFeedFetcher()

        self._libraries = libraries
        self._projects = projects
        self._audit = audit
        self._catalog = CatalogSyncAndImport(session, runtime, fetcher)
        self._customization = CustomizationSpecManager(libraries, projects, audit, runtime.clock)

    async def list_libraries(self, project_id: UUID) -> list[ContentLibraryView]:
        """
        List project content libraries with catalog item counts.

        :param project_id: owning project UUID.
        :return: The list of project content libraries with catalog item counts.
        """
        libraries = await self._libraries.list_libraries(project_id)
        counts = await self._libraries.item_counts(project_id)
        return [ContentLibraryView.of(lib, item_count=counts.get(lib.id, 0)) for lib in libraries]

    async def create_library(self, project_id: UUID, body: ContentLibraryCreate, *, actor: str) -> ContentLibraryView:
        """
        Create a local or subscribed content library inside ``project_id``.

        :param project_id: owning project UUID.
        :param body: library metadata and optional HTTPS subscription feed URL.
        :param actor: acting operator audit label.
        """
        if await self._projects.lock(project_id) is None:
            raise ProjectMissingError(str(project_id))

        url = validate_subscription_url(body.subscription_url) if body.subscription_url else None
        library = ContentLibrary(
            project_id=project_id,
            name=body.name,
            library_type=body.library_type,
            subscription_url=url,
            auto_sync=body.auto_sync,
            sync_interval_minutes=body.sync_interval_minutes,
            description=body.description,
        )
        try:
            await self._libraries.add_library(library)
        except DuplicateError as error:
            raise ContentLibraryConflictError("content library name already exists") from error

        self._audit.identity_event(actor=actor, action="library.create", project_id=project_id)
        return ContentLibraryView.of(library, item_count=0)

    async def delete_library(self, project_id: UUID, library_id: UUID, *, actor: str) -> None:
        """
        Delete a content library and its catalog items.

        :param project_id: owning project UUID.
        :param library_id: library UUID.
        :param actor: acting operator audit label.
        """
        library = await self._libraries.get_library(project_id, library_id)
        if library is None:
            raise ContentLibraryNotFoundError(str(library_id))

        await self._libraries.delete_library(library)
        self._audit.identity_event(actor=actor, action="library.delete", project_id=project_id)

    async def list_items(self, project_id: UUID, library_id: UUID) -> list[ContentLibraryItemView]:
        """
        List catalog entries inside ``library_id``.

        :param project_id: owning project UUID.
        :param library_id: library UUID.
        :return: The list of catalog entries inside ``library_id``.
        """
        if await self._libraries.get_library(project_id, library_id) is None:
            raise ContentLibraryNotFoundError(str(library_id))

        items = await self._libraries.list_items(project_id, library_id)
        return [ContentLibraryItemView.of(item) for item in items]

    async def add_local_item(
        self, project_id: UUID, library_id: UUID, body: ContentLibraryItemCreate, *, actor: str
    ) -> ContentLibraryItemView:
        """
        Register one versioned image or ISO entry inside ``library_id``.

        :param project_id: owning project UUID.
        :param library_id: target library UUID.
        :param body: item descriptor.
        :param actor: acting operator audit label.
        """
        if await self._libraries.lock_library(project_id, library_id) is None:
            raise ContentLibraryNotFoundError(str(library_id))

        url = validate_subscription_url(body.source_url) if body.source_url else None
        item = ContentLibraryItem(
            library_id=library_id,
            project_id=project_id,
            name=body.name,
            item_type=body.item_type,
            version=body.version,
            os_family=body.os_family,
            sha256=body.sha256,
            file_bytes=body.file_bytes,
            virtual_bytes=body.virtual_bytes,
            source_url=url,
        )
        try:
            await self._libraries.add_item(item)
        except DuplicateError as error:
            raise ContentLibraryConflictError("library item version already exists") from error

        self._audit.identity_event(actor=actor, action="library.item_add", project_id=project_id)
        return ContentLibraryItemView.of(item)

    async def delete_item(self, project_id: UUID, library_id: UUID, item_id: UUID) -> None:
        """
        Remove one catalog entry from ``library_id``.

        :param project_id: owning project UUID.
        :param library_id: library UUID.
        :param item_id: catalog item UUID.
        """
        item = await self._libraries.get_item(project_id, library_id, item_id)
        if item is None:
            raise ContentLibraryItemNotFoundError(str(item_id))

        await self._libraries.delete_item(item)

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
        return await self._catalog.sync_library(project_id, library_id, body, actor=actor)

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
        return await self._catalog.import_item(item_ref, body, attribution=attribution)

    async def list_specs(self, project_id: UUID) -> list[CustomizationSpecView]:
        """
        List all OS customization specifications owned by ``project_id``.

        :param project_id: owning project UUID.
        :return: All OS customization specifications owned by ``project_id``.
        """
        return await self._customization.list_specs(project_id)

    async def create_spec(
        self, project_id: UUID, body: CustomizationSpecCreate, *, actor: str
    ) -> CustomizationSpecView:
        """
        Create a reusable OS Customization Specification inside ``project_id``.

        :param project_id: owning project UUID.
        :param body: hostname pattern, guest identity, network and package settings.
        :param actor: acting operator audit label.
        """
        return await self._customization.create_spec(project_id, body, actor=actor)

    async def update_spec(
        self, project_id: UUID, spec_id: UUID, body: CustomizationSpecUpdate, *, actor: str
    ) -> CustomizationSpecView:
        """
        Update an existing OS Customization Specification in ``project_id``.

        :param project_id: owning project UUID.
        :param spec_id: customization specification UUID.
        :param body: fields to update.
        :param actor: acting operator audit label.
        """
        return await self._customization.update_spec(project_id, spec_id, body, actor=actor)

    async def delete_spec(self, project_id: UUID, spec_id: UUID, *, actor: str) -> None:
        """
        Delete an OS Customization Specification.

        :param project_id: owning project UUID.
        :param spec_id: customization specification UUID.
        :param actor: acting operator audit label.
        """
        await self._customization.delete_spec(project_id, spec_id, actor=actor)

    async def render_for_vm(self, project_id: UUID, spec_id: UUID, vm_name: str) -> CloudInitSpec:
        """
        Render a typed ``CloudInitSpec`` for ``vm_name`` from ``spec_id``.

        :param project_id: owning project UUID.
        :param spec_id: customization specification UUID.
        :param vm_name: provisioned VM name used to expand ``{name}``.
        """
        return await self._customization.render_for_vm(project_id, spec_id, vm_name)
