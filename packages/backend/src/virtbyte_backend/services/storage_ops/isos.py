"""
Project ISO library management and VM ISO attach/eject orchestration.
"""

import re
from collections.abc import AsyncIterator
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.compute import fingerprint
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.domain.task_request import TaskRequest
from virtbyte_backend.errors import (
    InvalidRequestError,
    IsoNotFoundError,
    IsoStateError,
    NodeNotFoundError,
    NodeUnavailableError,
    ProjectNotFoundError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.agent.base import AgentAddress
from virtbyte_backend.integrations.image_store import StoreError
from virtbyte_backend.models import IsoImage, ManagedVm
from virtbyte_backend.repositories.isos import IsoRepository
from virtbyte_backend.repositories.projects import ProjectRepository
from virtbyte_backend.schemas.compute import TaskAccepted
from virtbyte_backend.schemas.management import Configuration
from virtbyte_backend.schemas.storage_ops import IsoAttachRequest, IsoImageView, IsoReserveRequest, IsoUrlPullRequest
from virtbyte_backend.services.admission import Admission, require_current
from virtbyte_backend.services.management import ManagementService, require_live
from virtbyte_backend.services.storage_ops.port import StorageSupport
from virtbyte_contracts.agent import CAPABILITY_CONFIGURE, CAPABILITY_ISO_HOTSWAP
from virtbyte_contracts.commands import CommandKind, ConfigureSpec, HardwareProfile
from virtbyte_contracts.storage import IsoSource, PoolUrlPullSpec, VolumeUploadSpec

__all__ = ["IsoLibraryCoordinator", "safe_iso_volume_name"]


class IsoLibraryCoordinator:
    """
    Manages project ISO reservations, uploads, deletions, and VM ISO attach/eject tasks.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        management: ManagementService,
        support: StorageSupport,
    ) -> None:
        """
        Initialise the ISO library coordinator.

        :param session: shared request database session.
        :param admission: VM locking, node readiness, and task queueing helper.
        :param management: stopped-VM layout helper.
        :param support: shared storage guards.
        """
        self._ops = IsoRepository(session)
        self._projects = ProjectRepository(session)
        self._admission = admission

        self._management = management
        self._support = support

    async def list_isos(self, project_id: UUID) -> list[IsoImageView]:
        """
        List project ISO library entries.

        :param project_id: project UUID.
        :return: The list of project ISO library entries.
        """
        return [IsoImageView.of(iso) for iso in await self._ops.list_isos(project_id)]

    async def reserve_iso(self, project_id: UUID, body: IsoReserveRequest) -> IsoImageView:
        """
        Reserve metadata for uploading an ISO file into a libvirt storage pool or backend library.

        :param project_id: project UUID.
        :param body: ISO name, declared SHA-256, size, and optional libvirt pool target.
        """
        if body.node_id is None or body.pool_uuid is None:
            self._support.require_store()

        if await self._projects.lock(project_id) is None:
            raise ProjectNotFoundError(str(project_id))

        volume_name: str | None = None
        if body.pool_uuid is not None and body.node_id is not None:
            await self._support.require_storage_node(body.node_id)
            volume_name = body.volume_name or safe_iso_volume_name(body.name)

        iso = IsoImage(
            project_id=project_id,
            name=body.name.strip(),
            sha256=body.sha256,
            size_bytes=body.size_bytes,
            node_id=body.node_id,
            pool_uuid=body.pool_uuid,
            volume_name=volume_name,
            state="UPLOADING",
        )
        await self._ops.add_iso(iso)
        return IsoImageView.of(iso)

    async def upload_iso(
        self, project_id: UUID, iso_id: UUID, chunks: AsyncIterator[bytes], declared_length: int
    ) -> IsoImageView:
        """
        Receive and verify an ISO file upload into the target libvirt pool or backend store.

        :param project_id: project UUID.
        :param iso_id: reserved ISO UUID.
        :param chunks: request body stream.
        :param declared_length: HTTP ``Content-Length``.
        """
        iso = await self._ops.get_iso(project_id, iso_id)
        if iso is None:
            raise IsoNotFoundError(str(iso_id))

        if iso.state != "UPLOADING":
            raise IsoStateError(iso.state)

        if declared_length != iso.size_bytes:
            await self._mark_iso_failed(iso)
            raise InvalidRequestError("Content-Length does not match reserved ISO size")

        if iso.pool_uuid is not None and iso.volume_name is not None:
            return await self._upload_iso_to_pool(iso, chunks)

        store = self._support.require_store()
        relative = f"artifacts/iso-{iso.id}/image.iso"
        try:
            upload = await store.receive(relative, chunks, iso.size_bytes)
        except StoreError as error:
            await self._mark_iso_failed(iso)
            raise InvalidRequestError(str(error)) from error
        except HTTPException:
            await self._mark_iso_failed(iso)
            raise

        if upload.size != iso.size_bytes or upload.sha256 != iso.sha256:
            store.remove(relative)
            await self._mark_iso_failed(iso)
            raise InvalidRequestError("uploaded ISO size or SHA-256 does not match reservation")

        iso.artifact_path = relative
        iso.state = "READY"
        return IsoImageView.of(iso)

    async def pull_iso_from_url(self, project_id: UUID, body: IsoUrlPullRequest) -> IsoImageView:
        """
        Pull an ISO from ``body.source_url`` directly onto ``body.pool_uuid`` and record a READY ``IsoImage``.

        :param project_id: project UUID.
        :param body: ISO name, URL, target node/pool, and optional digest/byte bounds.
        """
        if await self._projects.lock(project_id) is None:
            raise ProjectNotFoundError(str(project_id))

        node = await self._support.require_storage_node(body.node_id)
        volume_name = body.volume_name or safe_iso_volume_name(body.name)
        spec = PoolUrlPullSpec(
            source_url=body.source_url,
            volume_name=volume_name,
            media_kind="iso",
            expected_sha256=body.expected_sha256,
            expected_bytes=body.expected_bytes,
        )
        try:
            pulled = await self._support.require_agents().pull_pool_volume_from_url(
                node.endpoint, pin=node.certificate_sha256, pool_uuid=body.pool_uuid, spec=spec
            )
        except AgentError as error:
            raise InvalidRequestError(str(error)) from error

        iso = IsoImage(
            project_id=project_id,
            name=body.name.strip(),
            sha256=pulled.sha256,
            size_bytes=pulled.file_bytes,
            node_id=body.node_id,
            pool_uuid=body.pool_uuid,
            volume_name=pulled.volume.name,
            state="READY",
        )
        await self._ops.add_iso(iso)
        return IsoImageView.of(iso)

    async def delete_iso(self, project_id: UUID, iso_id: UUID) -> None:
        """
        Remove an ISO library entry and delete its libvirt pool volume or backend file if present.

        :param project_id: project UUID.
        :param iso_id: ISO image UUID.
        """
        iso = await self._ops.get_iso(project_id, iso_id, lock=True)
        if iso is None:
            raise IsoNotFoundError(str(iso_id))

        if await self._ops.iso_in_use(project_id, iso_id):
            raise IsoStateError("IN_USE: eject the ISO from its VMs and wait for media changes to finish")

        if iso.pool_uuid is not None and iso.volume_name is not None:
            await self._delete_pool_iso_volume(iso, strict=iso.state == "READY")
        elif iso.artifact_path and self._support.store is not None:
            self._support.store.remove(f"artifacts/iso-{iso.id}")

        await self._ops.delete_iso(iso)

    async def attach_iso(
        self,
        project_id: UUID,
        vm_id: UUID,
        *,
        body: IsoAttachRequest,
        context: OperationContext,
    ) -> TaskAccepted:
        """
        Mount or eject an ISO library image via a durable ``CONFIGURE`` task.

        :param project_id: project UUID.
        :param vm_id: managed VM UUID.
        :param body: the requested operation parameters.
        :param context: actor, request correlation ID, and idempotency key.
        :return: The accepted task, including its replay status.
        """
        digest = fingerprint(vm=vm_id, iso=body.iso_image_id, generation=body.expected_generation, op="iso.attach")
        vm = await self._admission.lock_vm(project_id, vm_id)

        task_request = TaskRequest(context, "vm.iso", digest)
        replay = await self._admission.replayed(project_id, task_request)
        if replay is not None:
            return TaskAccepted.of(replay, replayed=True)

        iso_source = await self._resolve_iso_source(project_id, body.iso_image_id)
        require_live(vm)
        require_current(vm, body.expected_generation)

        state = await self._admission.guest_state(vm)
        live = state in ("running", "paused")
        capability = CAPABILITY_ISO_HOTSWAP if live else CAPABILITY_CONFIGURE
        node = await self._admission.ready_node(vm.node_id, CommandKind.CONFIGURE, capability)
        if not live:
            await self._management.require_stopped(vm)

        spec = await self.build_current_configure(vm, iso=iso_source)
        if live:
            spec = spec.model_copy(update={"iso_only": True})

        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.CONFIGURE, spec))
        self._admission.record(task, task_request)
        return TaskAccepted.of(task, replayed=False)

    async def build_current_configure(self, vm: ManagedVm, *, iso: IsoSource | None) -> ConfigureSpec:
        """
        Build a ``ConfigureSpec`` preserving current VM hardware, disks and NICs with updated ``iso``.

        :param vm: locked managed VM.
        :param iso: updated ISO mount target or ``None``.
        :return: A ``ConfigureSpec`` preserving current VM hardware, disks and NICs with updated ``iso``.
        """
        hw = HardwareProfile.model_validate(vm.hardware or {})
        cfg = Configuration(vcpus=vm.vcpus, memory_mib=max(64, vm.memory_bytes // (1 << 20)), hardware=hw)
        layout = await self._management.disk_layout(vm)
        extra_nics = await self._management._resolve_extra_nics(vm, cfg)
        return ConfigureSpec(
            vcpus=cfg.vcpus,
            memory_mib=cfg.memory_mib,
            hardware=cfg.hardware,
            storage_pool_uuid=layout.storage_pool_uuid,
            data_disk_count=layout.data_disk_count,
            has_seed=layout.has_seed,
            attached_disks=layout.attached_disks,
            extra_nics=extra_nics,
            iso=iso,
            owned_disk_pools=await self._management.owned_disk_pools(vm),
        )

    async def _resolve_iso_source(self, project_id: UUID, iso_image_id: UUID | None) -> IsoSource | None:
        """
        Resolve and validate a READY ISO library item or return ``None`` for detach.

        :param project_id: project UUID.
        :param iso_image_id: ISO UUID or ``None``.
        """
        if iso_image_id is None:
            return None

        iso = await self._ops.get_iso(project_id, iso_image_id, lock=True)
        if iso is None:
            raise IsoNotFoundError(str(iso_image_id))

        if iso.state != "READY":
            raise IsoStateError(iso.state)

        return IsoSource(
            iso_id=iso.id,
            sha256=iso.sha256,
            file_bytes=iso.size_bytes,
            pool_uuid=iso.pool_uuid,
            volume_name=iso.volume_name,
        )

    async def _upload_iso_to_pool(self, iso: IsoImage, chunks: AsyncIterator[bytes]) -> IsoImageView:
        """
        Stream ISO bytes straight into the reserved libvirt storage pool volume on the node agent.

        :param iso: locked/reserved ``IsoImage`` targeting a libvirt pool.
        :param chunks: request upload stream.
        """
        node_id, pool_uuid, volume_name = iso.node_id, iso.pool_uuid, iso.volume_name
        if node_id is None or pool_uuid is None:
            raise InvalidRequestError("ISO entry is missing libvirt pool location")

        if volume_name is None:
            raise InvalidRequestError("ISO entry is missing libvirt pool location")

        node = await self._support.require_storage_node(node_id)
        agents = self._support.require_agents()
        try:
            await agents.upload_pool_volume_content(
                AgentAddress(node.endpoint, node.certificate_sha256),
                VolumeUploadSpec(
                    pool_uuid, volume_name, iso.size_bytes, fmt="raw", expected_sha256=iso.sha256, validate_image=False
                ),
                chunks,
            )
        except AgentError as error:
            await self._mark_iso_failed(iso)
            raise InvalidRequestError(str(error)) from error
        except HTTPException:
            await self._mark_iso_failed(iso)
            raise

        iso.state = "READY"
        return IsoImageView.of(iso)

    async def _delete_pool_iso_volume(self, iso: IsoImage, *, strict: bool) -> None:
        """
        Delete an ISO's libvirt pool volume when present; raise on non-404 errors only if ``strict``.

        :param iso: ISO library row targeting a libvirt storage pool.
        :param strict: require volume removal verification (true for READY ISOs, false for stuck/failed uploads).
        """
        if iso.pool_uuid is None or iso.volume_name is None:
            return

        if iso.node_id is None:
            if strict:
                raise InvalidRequestError("pool-backed ISO is missing node_id")

            return

        try:
            node = await self._support.require_storage_node(iso.node_id)
            await self._support.require_agents().delete_pool_volume(
                AgentAddress(node.endpoint, node.certificate_sha256),
                pool_uuid=iso.pool_uuid,
                volume_name=iso.volume_name,
            )
        except (AgentError, NodeNotFoundError, NodeUnavailableError) as error:
            missing_volume = "404" in str(error) or "not found" in str(error).lower()
            if strict and not missing_volume:
                raise InvalidRequestError(str(error)) from error

    async def _mark_iso_failed(self, iso: IsoImage) -> None:
        """
        Persist ``FAILED`` state for a failed or interrupted ISO upload before raising the HTTP error.

        :param iso: reserved ISO library row.
        """
        iso.state = "FAILED"
        await self._ops.commit()


def safe_iso_volume_name(raw_name: str) -> str:
    """
    Convert an ISO display name into a valid ``.iso`` libvirt volume filename.

    :param raw_name: user-supplied ISO name.
    """
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", raw_name.strip()).strip(".-") or "image"
    if not stem.lower().endswith(".iso"):
        stem = f"{stem[:120]}.iso"

    return stem[:128]
