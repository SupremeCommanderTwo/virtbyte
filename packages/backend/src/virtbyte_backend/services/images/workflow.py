"""
Image upload tickets, validation claims, streaming upload receiver, and validation state transitions.
"""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Final
from uuid import UUID

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.images import ImageState
from virtbyte_backend.errors import ImageStateError, UploadFencedError, UploadInterruptedError
from virtbyte_backend.integrations.image_store import ImageStore, StoreError, Upload
from virtbyte_backend.models import ImageVersion
from virtbyte_backend.repositories.images import ImageRepository
from virtbyte_backend.services.image_validation import Normalized
from virtbyte_contracts.storage import VolumeUploadResult

__all__ = [
    "UPLOAD_DEADLINE_SECONDS",
    "ImageValidationCoordinator",
    "UploadTicket",
    "ValidationClaim",
    "mismatch_reason",
    "publish_image_metadata",
    "receive_upload",
    "source_path_for",
]

VALIDATION_LEASE = timedelta(minutes=15)
MAX_VALIDATIONS: Final[int] = 3
UPLOAD_DEADLINE_SECONDS: Final[int] = 300
UPLOAD_FAILURES: dict[type[Exception], str] = {
    StoreError: "size_mismatch",
    TimeoutError: "upload_timeout",
    UploadInterruptedError: "upload_incomplete",
}


@dataclass(frozen=True, slots=True)
class UploadTicket:
    """
    The right to upload one version's bytes, valid while its epoch is current.
    """

    image_id: UUID
    project_id: UUID
    epoch: int
    expected_bytes: int
    expected_sha256: str
    source_path: str
    pool_uuid: UUID | None = None


@dataclass(frozen=True, slots=True)
class ValidationClaim:
    """
    The right to validate one version, valid while its epoch is current.
    """

    image_id: UUID
    epoch: int
    source_path: str


class ImageValidationCoordinator:
    """
    Handles leased validation claiming, fenced completion/failure, and upload lease expiry.
    """

    def __init__(self, images: ImageRepository, clock: Clock) -> None:
        """
        Bind the image repository and clock source.

        :param images: image repository.
        :param clock: clock source.
        """
        self._images = images
        self._clock = clock

    async def expire_uploads(self) -> list[str]:
        """
        Fail uploads whose lease ran out, so a late uploader cannot publish.

        :return: the relative source paths whose bytes may now be deleted.
        """
        now = self._clock()
        expired: list[str] = []
        for image in await self._images.expired_uploads(now):
            image.state = ImageState.FAILED.value
            image.error_code = "upload_expired"
            image.lease_until = None
            if image.source_path is not None:
                expired.append(image.source_path)

            image.source_path = None

        return expired

    async def claim_validation(self) -> ValidationClaim | None:
        """
        Claim the oldest version that needs validation, with a fenced lease.

        :return: the claim, or ``None`` if nothing is waiting.
        """
        now = self._clock()
        image = await self._images.next_to_validate(now)
        if image is None or image.source_path is None:
            return None

        if image.attempts >= MAX_VALIDATIONS:
            image.state = ImageState.FAILED.value
            image.error_code = "too_many_attempts"
            return None

        image.state = ImageState.VALIDATING.value
        image.claim_epoch += 1
        image.lease_until = now + VALIDATION_LEASE
        image.attempts += 1
        return ValidationClaim(image.id, image.claim_epoch, image.source_path)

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
        :return: the source path, which may now be deleted.
        :raises UploadFencedError: if a newer claim superseded this one.
        """
        image = await self._fenced_validation(claim)
        old_source = image.source_path or claim.source_path

        image.artifact_path = artifact_path
        publish_image_metadata(image, result)
        image.source_path = None
        return old_source

    async def fail_validation(self, claim: ValidationClaim, code: str) -> str:
        """
        Record that validation refused the image, unless the claim was fenced.

        :param claim: the validation's claim.
        :param code: a short, safe reason.
        :return: the source path, which may now be deleted.
        :raises UploadFencedError: if a newer claim superseded this one.
        """
        image = await self._fenced_validation(claim)
        old_source = image.source_path or claim.source_path

        image.state = ImageState.FAILED.value
        image.error_code = code
        image.lease_until = None
        image.source_path = None
        return old_source

    async def _fenced_validation(self, claim: ValidationClaim) -> ImageVersion:
        """
        Lock a version and require the claim's epoch to still be current.

        :param claim: the validation's claim.
        :raises UploadFencedError: if the epoch moved on or the state is not VALIDATING.
        """
        image = await self._images.lock_by_id(claim.image_id)
        fenced = image is None or image.claim_epoch != claim.epoch or image.state != ImageState.VALIDATING
        if fenced or image is None:
            raise UploadFencedError(str(claim.image_id))

        return image


async def receive_upload(
    store: ImageStore, ticket: UploadTicket, chunks: AsyncIterator[bytes], declared_bytes: int | None
) -> tuple[Upload | None, str | None]:
    """
    Stream the bytes into the store within the deadline.

    :param store: where the bytes go.
    :param ticket: the upload's lease.
    :param chunks: the bytes as they arrive.
    :param declared_bytes: the length the client declared, if it did.
    :return: what arrived, or the reason the upload failed.
    """
    if declared_bytes is not None and declared_bytes != ticket.expected_bytes:
        return None, "size_mismatch"

    try:
        async with asyncio.timeout(UPLOAD_DEADLINE_SECONDS):
            upload = await store.receive(ticket.source_path, chunks, ticket.expected_bytes)
    except (StoreError, TimeoutError, UploadInterruptedError) as error:
        return None, _failure_code(error)

    return upload, None


def source_path_for(store: ImageStore | None, image: ImageVersion) -> str:
    """
    Return where the upload of the version's current epoch goes.

    :param store: the byte store.
    :param image: the version, whose epoch was just advanced.
    :raises ImageStateError: if image storage is not configured.
    :return: Where the upload of the version's current epoch goes.
    """
    if store is None:
        raise ImageStateError("image storage is not configured")

    return store.source_path(image.id, image.claim_epoch)


def publish_image_metadata(image: ImageVersion, result: Normalized | VolumeUploadResult) -> None:
    """
    Publish a successfully validated image's content identity and ready state.

    :param image: Locked image version after the caller validates its claim.
    :param result: Verified normalization metadata from the backend or host agent.
    :return: None after publishing readiness and clearing the validation lease and error.
    """
    image.sha256 = result.sha256
    image.file_bytes = result.file_bytes
    image.virtual_bytes = result.virtual_bytes
    image.source_format = result.source_format

    image.lease_until = None
    image.error_code = None
    image.state = ImageState.READY.value


def mismatch_reason(ticket: UploadTicket, upload: Upload | None) -> str | None:
    """
    Compare what arrived with what was reserved.

    :param ticket: the reservation.
    :param upload: what arrived.
    """
    if upload is None:
        return "upload_incomplete"

    if upload.size != ticket.expected_bytes:
        return "size_mismatch"

    if upload.sha256 != ticket.expected_sha256:
        return "checksum_mismatch"

    return None


def _failure_code(error: Exception) -> str:
    """
    Name why an upload stream ended early, for the version's error code.

    :param error: what stopped the stream.
    """
    return next(code for kind, code in UPLOAD_FAILURES.items() if isinstance(error, kind))
