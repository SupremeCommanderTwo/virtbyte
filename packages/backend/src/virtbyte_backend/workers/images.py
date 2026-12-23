"""
Validates uploaded images in the background, one at a time.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass

from virtbyte_backend.db import Database
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.errors import ImageRejectedError, UploadFencedError
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.integrations.image_tool import ImageTool
from virtbyte_backend.services.image_validation import normalize
from virtbyte_backend.services.images import ImageService, ValidationClaim

__all__ = ["ImageWorker", "ImageWorkerOptions"]

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ImageWorkerOptions:
    """
    Clock and idle validation scan interval.
    """

    clock: Clock
    interval: float


class ImageWorker:
    """
    Claims pending uploads, normalizes them in the sandbox and publishes READY.
    """

    def __init__(self, database: Database, store: ImageStore, tool: ImageTool, options: ImageWorkerOptions) -> None:
        """
        Create the worker.

        :param database: where versions are stored; each change is its own transaction.
        :param store: where the bytes live.
        :param tool: the sandboxed qemu-img.
        :param options: clock and scan interval.
        """
        self._database = database
        self._store = store
        self._clock = options.clock

        self._tool = tool
        self._interval = options.interval
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        """
        Begin validating in the background.
        """
        self._task = asyncio.create_task(self._run(), name="virtbyte-image-worker")

    async def stop(self) -> None:
        """
        Stop; a claimed version keeps its lease and is validated again later.
        """
        if self._task is None:
            return

        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task

        self._task = None

    def wake(self) -> None:
        """
        Look for work now instead of at the next interval.
        """
        self._wake.set()

    async def run_once(self) -> bool:
        """
        Expire stale uploads and validate at most one version.

        :return: whether a version was validated.
        """
        async with self._images() as images:
            expired = await images.expire_uploads()

        for path in expired:
            self._store.remove(str(path).rsplit("/", 1)[0])

        async with self._images() as images:
            claim = await images.claim_validation()

        if claim is None:
            return False

        await self._validate(claim)
        return True

    async def _validate(self, claim: ValidationClaim) -> None:
        """
        Normalize one claimed version and publish the outcome.

        :param claim: the claimed version.
        """
        store = self._store
        work = store.prepare(store.work_directory(claim.image_id, claim.epoch))
        source = store.absolute(claim.source_path)
        try:
            (work / "source").hardlink_to(source)
            result = await normalize(self._tool, work)

            artifact = store.artifact_path(claim.image_id, claim.epoch)
            result.path.replace(store.absolute(artifact))
            async with self._images() as images:
                old = await images.commit_ready(
                    claim,
                    artifact_path=artifact,
                    result=result,
                )

            store.remove(old.rsplit("/", 1)[0])
        except ImageRejectedError as error:
            await self._reject(claim, error.code)
        except UploadFencedError:
            # A newer claim owns the version; this epoch's files are only ours.
            store.remove(store.artifact_path(claim.image_id, claim.epoch))
        finally:
            store.remove(store.work_directory(claim.image_id, claim.epoch))

    async def _reject(self, claim: ValidationClaim, code: str) -> None:
        """
        Record a refusal and delete the refused bytes.

        :param claim: the claimed version.
        :param code: why it was refused.
        """
        try:
            async with self._images() as images:
                old = await images.fail_validation(claim, code)
        except UploadFencedError:
            return

        self._store.remove(old.rsplit("/", 1)[0])

    @asynccontextmanager
    async def _images(self) -> AsyncIterator[ImageService]:
        """
        Open an image service in a transaction of its own.

        :yields: The image service bound to the active transaction.
        """
        async with self._database.transaction() as session:
            yield ImageService(session, self._store, self._clock)

    async def _run(self) -> None:
        """
        Validate forever, surviving a failed round.
        """
        # layout-while: The worker remains active until cancellation.
        while True:
            try:
                # layout-while: Drain queued image work until no item is available.
                while await self.run_once():
                    pass
            except Exception:
                # A round must never kill the loop: log it and try again next time.
                LOGGER.exception("image validation round failed")

            with suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self._interval)

            self._wake.clear()
