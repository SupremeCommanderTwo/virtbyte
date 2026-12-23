"""
Image version service facade handling reservations, streaming uploads, queries, and validation delegation.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from typing import TYPE_CHECKING, Final
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.images import ImageState
from virtbyte_backend.domain.list_queries import MAX_PAGE_SIZE, ImageQuery
from virtbyte_backend.domain.storage_transfer import ResourceAttribution, UploadStream
from virtbyte_backend.errors import (
    ImageLimitError,
    ImageNotFoundError,
    ImageProjectMissingError,
    ImageStateError,
    ImageStorageMissingError,
    UploadFencedError,
    UploadInProgressError,
)
from virtbyte_backend.integrations.image_store import ImageStore, Upload
from virtbyte_backend.models import ImageVersion
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.images import ImageRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.projects import ProjectRepository
from virtbyte_backend.schemas.images import ImagePage, ImageReserve, ImageUrlPullRequest, ImageView
from virtbyte_backend.services.image_validation import Normalized
from virtbyte_backend.services.images.pool_media import (
    ImagePoolLimits,
    PoolMediaCoordinator,
    require_storage_node,
    safe_image_volume_name,
)
from virtbyte_backend.services.images.workflow import (
    ImageValidationCoordinator,
    UploadTicket,
    ValidationClaim,
    mismatch_reason,
    receive_upload,
    source_path_for,
)

if TYPE_CHECKING:
    from virtbyte_backend.services.storage_ops.port import StorageAgentPort

__all__ = ["MAX_CONCURRENT_UPLOADS", "ImageService"]

MAX_VERSIONS_PER_PROJECT: Final[int] = 64
MAX_RESERVED_BYTES: Final[int] = 8 << 30
UPLOAD_LEASE = timedelta(minutes=6)
MAX_CONCURRENT_UPLOADS: Final[int] = 2


class ImageService:
    """
    Reads and changes image versions; the byte handling lives in the store.
    """

    def __init__(
        self,
        session: AsyncSession,
        store: ImageStore | None,
        clock: Clock,
        *,
        agents: StorageAgentPort | None = None,
    ) -> None:
        """
        Create the service.

        :param session: the request's database session; the caller commits it.
        :param store: optional backend byte store; ``None`` when only using libvirt pools.
        :param clock: the source of the current time.
        :param agents: optional mTLS agent port for pool-backed image uploads and cleanup.
        """
        self._session = session
        self._images = ImageRepository(session)
        self._nodes = NodeRepository(session)
        self._projects = ProjectRepository(session)
        self._audit = AuditRepository(session)

        self.store = store
        self._pool_media = PoolMediaCoordinator(session, agents)
        self._clock = clock
        self._validation = ImageValidationCoordinator(self._images, clock)

    async def reserve(self, project_id: UUID, new: ImageReserve, *, actor: str) -> ImageView:
        """
        Reserve a version for bytes uploaded either to a libvirt pool or backend storage.

        :param project_id: the project.
        :param new: the label, checksum, size, and optional libvirt pool target.
        :param actor: the audit label of who acts.
        :raises ImageProjectMissingError: if the project does not exist.
        :raises ImageLimitError: if the project has too many versions or bytes.
        :raises ImageStorageMissingError: if neither pool target nor backend store is configured.
        """
        has_pool = new.node_id is not None and new.pool_uuid is not None
        if not has_pool:
            self._require_store()

        volume_name: str | None = None
        if new.pool_uuid is not None and new.node_id is not None:
            await require_storage_node(self._nodes, new.node_id)
            volume_name = new.volume_name or safe_image_volume_name(new.name)

        image = ImageVersion(
            project_id=project_id,
            name=new.name,
            source_sha256=new.sha256,
            source_bytes=new.file_bytes,
            node_id=new.node_id,
            pool_uuid=new.pool_uuid,
            volume_name=volume_name,
            state=ImageState.UPLOADING.value,
        )
        if await self._projects.lock(project_id) is None:
            raise ImageProjectMissingError(str(project_id))

        count, reserved = await self._images.reservations(project_id)
        if count + 1 > MAX_VERSIONS_PER_PROJECT:
            raise ImageLimitError("too many image versions in the project")

        if reserved + new.file_bytes > MAX_RESERVED_BYTES:
            raise ImageLimitError("too many reserved bytes in the project")

        await self._images.add(image)
        self._audit.identity_event(actor=actor, action="image.reserve", project_id=project_id)
        return ImageView.of(image)

    async def pull_from_url(
        self, project_id: UUID, body: ImageUrlPullRequest, *, actor: str, owner_user_id: UUID | None = None
    ) -> ImageView:
        """
        Pull a cloud image URL straight into an agent libvirt pool and mark it ``READY``.

        :param project_id: project UUID.
        :param body: pull URL, target node/pool and optional checksum/size bounds.
        :param actor: acting operator audit label.
        :param owner_user_id: optional owner user UUID.
        """
        return await self._pool_media.pull_image(
            project_id,
            body,
            ResourceAttribution(actor, owner_user_id),
            ImagePoolLimits(MAX_VERSIONS_PER_PROJECT, MAX_RESERVED_BYTES),
        )

    async def upload(
        self, project_id: UUID, image_id: UUID, chunks: AsyncIterator[bytes], declared_bytes: int | None
    ) -> ImageView:
        """
        Stream uploaded image bytes to the configured libvirt pool volume or backend image store.

        :param project_id: the project the version must belong to.
        :param image_id: the version.
        :param chunks: the bytes as they arrive.
        :param declared_bytes: the length the client declared, if it did.
        """
        ticket = await self.begin_upload(project_id, image_id)
        if ticket.pool_uuid is not None:
            locked = await self._lock_image(project_id, image_id)
            return await self._pool_media.upload_image(
                locked, UploadStream(chunks, declared_bytes), expected_epoch=ticket.epoch
            )

        store = self._require_store()
        upload, failure = await receive_upload(store, ticket, chunks, declared_bytes)

        folder = ticket.source_path.rsplit("/", 1)[0]
        try:
            image = await self.finish_upload(ticket, upload, failure)
        except UploadFencedError:
            store.remove(folder)
            raise

        if image.state == ImageState.FAILED:
            store.remove(folder)

        return ImageView.of(image)

    async def begin_upload(self, project_id: UUID, image_id: UUID) -> UploadTicket:
        """
        Take the upload lease of a version, fencing any earlier uploader.

        :param project_id: the project the version must belong to.
        :param image_id: the version.
        """
        now = self._clock()
        image = await self._lock_image(project_id, image_id)
        if image.state not in (ImageState.UPLOADING, ImageState.FAILED):
            raise ImageStateError(image.state)

        lease_active = image.state == ImageState.UPLOADING and image.lease_until is not None and image.lease_until > now
        if lease_active:
            raise UploadInProgressError(str(image_id))

        image.state = ImageState.UPLOADING.value
        image.claim_epoch += 1
        image.lease_until = now + UPLOAD_LEASE
        image.attempts = 0

        image.error_code = None
        if image.pool_uuid is None:
            store = self._require_store()
            image.source_path = source_path_for(store, image)
        else:
            image.source_path = None

        await self._session.commit()
        return UploadTicket(
            image_id=image.id,
            project_id=project_id,
            epoch=image.claim_epoch,
            expected_bytes=image.source_bytes,
            expected_sha256=image.source_sha256,
            source_path=image.source_path or "",
            pool_uuid=image.pool_uuid,
        )

    async def finish_upload(self, ticket: UploadTicket, upload: Upload | None, failure: str | None) -> ImageVersion:
        """
        Publish an upload's result, unless a newer epoch superseded it.

        :param ticket: the upload's ticket.
        :param upload: what arrived, if the body was read completely.
        :param failure: a reason code if it was not.
        """
        image = await self._lock_image(ticket.project_id, ticket.image_id)
        if image.claim_epoch != ticket.epoch or image.state != ImageState.UPLOADING:
            raise UploadFencedError(str(ticket.image_id))

        code = failure or mismatch_reason(ticket, upload)
        image.lease_until = None
        if code is not None:
            image.state = ImageState.FAILED.value
            image.error_code = code
            image.source_path = None
            return image

        image.state = ImageState.PENDING.value
        return image

    async def expire_uploads(self) -> list[str]:
        """
        Fail uploads whose lease ran out, so a late uploader cannot publish.

        :return: the relative source paths whose bytes may now be deleted.
        """
        return await self._validation.expire_uploads()

    async def claim_validation(self) -> ValidationClaim | None:
        """
        Claim the oldest version that needs validation, with a fenced lease.

        :return: the claim, or ``None`` if nothing is waiting.
        """
        return await self._validation.claim_validation()

    async def commit_ready(
        self,
        claim: ValidationClaim,
        *,
        artifact_path: str,
        result: Normalized,
    ) -> str:
        """
        Publish a validated artifact, unless the claim was fenced.

        :param claim: the validation's claim.
        :param artifact_path: the relative path of the normalized file.
        :param result: normalized artifact metadata.
        """
        return await self._validation.commit_ready(
            claim,
            artifact_path=artifact_path,
            result=result,
        )

    async def fail_validation(self, claim: ValidationClaim, code: str) -> str:
        """
        Record that validation refused the image, unless the claim was fenced.

        :param claim: the validation's claim.
        :param code: a short, safe reason.
        """
        return await self._validation.fail_validation(claim, code)

    async def list_images(self, project_id: UUID, query: ImageQuery) -> ImagePage:
        """
        Return a page of a project's versions, ordered by id.

        :param project_id: the project.
        :param query: paging and filter criteria.
        :return: A page of a project's versions, ordered by id.
        """
        query = query.capped(MAX_PAGE_SIZE)
        page = await self._images.page(project_id, query.lookahead())
        return ImagePage.from_items([ImageView.of(image) for image in page], query.limit)

    async def get_image(self, project_id: UUID, image_id: UUID) -> ImageView:
        """
        Return one version of a project.

        :param project_id: the project.
        :param image_id: the version.
        :raises ImageNotFoundError: if it is not in the project.
        :return: One version of a project.
        """
        image = await self._images.get(project_id, image_id)
        if image is None:
            raise ImageNotFoundError(str(image_id))

        return ImageView.of(image)

    async def delete_image(self, project_id: UUID, image_id: UUID, *, actor: str) -> None:
        """
        Delete an unreferenced image version and its backing libvirt pool volume or store folder.

        :param project_id: the project.
        :param image_id: the version.
        :param actor: caller audit label.
        """
        image = await self._lock_image(project_id, image_id)
        if await self._images.is_referenced(image_id):
            raise ImageStateError("image is still referenced by a VM or template")

        if image.pool_uuid is not None and image.volume_name is not None:
            await self._pool_media.delete_image(image)
        elif image.artifact_path and self.store is not None:
            self.store.remove(image.artifact_path.rsplit("/", 1)[0])
        elif image.source_path and self.store is not None:
            self.store.remove(image.source_path.rsplit("/", 1)[0])

        await self._images.delete(image)
        self._audit.identity_event(actor=actor, action="image.delete", project_id=project_id)

    def _require_store(self) -> ImageStore:
        """
        Return the byte store.

        :raises ImageStorageMissingError: if image storage is not configured.
        :return: The byte store.
        """
        if self.store is None:
            raise ImageStorageMissingError("image storage is not configured")

        return self.store

    async def _lock_image(self, project_id: UUID, image_id: UUID) -> ImageVersion:
        """
        Lock a project's version row until the transaction ends.

        :param project_id: the project the version must belong to.
        :param image_id: the version.
        :raises ImageNotFoundError: if it is not in the project.
        """
        image = await self._images.lock(project_id, image_id)
        if image is None:
            raise ImageNotFoundError(str(image_id))

        return image
