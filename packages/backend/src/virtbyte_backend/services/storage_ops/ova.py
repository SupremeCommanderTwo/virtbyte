"""
OVA archive export queueing/streaming/deletion and OVA upload import orchestration.
"""

import asyncio
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Final
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.compute import fingerprint
from virtbyte_backend.domain.images import ImageState
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.storage import parse_ova_archive
from virtbyte_backend.domain.storage_transfer import PoolDestination, UploadStream
from virtbyte_backend.domain.task_intent import TaskIntent
from virtbyte_backend.domain.task_request import TaskRequest
from virtbyte_backend.errors import (
    HostPoolNotFoundError,
    InvalidRequestError,
    NodeUnavailableError,
    OvaExportNotFoundError,
    OvaImportError,
    ProjectNotFoundError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.image_store import StoreError
from virtbyte_backend.models import ImageVersion, ManagedVm, OperationTask, OvaExport, VmTemplate
from virtbyte_backend.repositories.images import ImageRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.projects import ProjectRepository
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.storage_ops import StorageOpsRepository
from virtbyte_backend.repositories.templates import TemplateRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.schemas.storage_ops import OvaAccepted, OvaExportRequest, OvaExportView, OvaImportView
from virtbyte_backend.services.admission import Admission, require_current
from virtbyte_backend.services.images.pool_media import PoolMediaCoordinator
from virtbyte_backend.services.management import ManagementService, require_live
from virtbyte_backend.services.storage_ops.port import GIB, StorageSupport
from virtbyte_contracts.agent import CAPABILITY_STORAGE_ADMIN
from virtbyte_contracts.commands import BackupDiskSpec, CommandKind, OvaExportSpec

__all__ = ["MAX_OVA_DISK_BYTES", "OvaCoordinator"]

MAX_OVA_DISK_BYTES: Final[int] = 1 << 30


class OvaCoordinator:
    """
    Coordinates OVA archive export, streaming download, deletion, and OVA import.
    """

    def __init__(
        self,
        session: AsyncSession,
        admission: Admission,
        management: ManagementService,
        support: StorageSupport,
    ) -> None:
        """
        Initialize the OVA coordinator with its request-scoped dependencies.

        :param session: request database session.
        :param admission: VM lock and task queueing helper.
        :param management: stopped-VM layout helper.
        :param support: shared node and store guards.
        """
        self._ops = StorageOpsRepository(session)
        self._nodes = NodeRepository(session)
        self._projects = ProjectRepository(session)
        self._storage = StorageRepository(session)
        self._vms = ManagedVmRepository(session)

        self._images = ImageRepository(session)
        self._templates = TemplateRepository(session)
        self._admission = admission
        self._management = management

        self._support = support
        self._pool_media = PoolMediaCoordinator(session, support.agents)

    async def list_ova_exports(self, project_id: UUID, vm_id: UUID) -> list[OvaExportView]:
        """
        List OVA exports created for a project VM.

        :param project_id: project UUID.
        :param vm_id: managed VM UUID.
        :return: The list of oVA exports created for a project VM.
        """
        return [OvaExportView.of(e) for e in await self._ops.list_ova_exports(project_id, vm_id)]

    async def start_ova_export(
        self,
        project_id: UUID,
        vm_id: UUID,
        *,
        body: OvaExportRequest,
        context: OperationContext,
    ) -> OvaAccepted:
        """
        Queue a durable OVA export archive job for a stopped VM.

        :param project_id: project UUID.
        :param vm_id: managed VM UUID.
        :param body: the requested operation parameters.
        :param context: actor, request correlation ID, and idempotency key.
        """
        digest = fingerprint(vm=vm_id, name=body.name, generation=body.expected_generation, op="ova.export")
        vm = await self._admission.lock_vm(project_id, vm_id)

        task_request = TaskRequest(context, "vm.ova_export", digest)
        replay = await self._admission.replayed(project_id, task_request)
        if replay is not None:
            return _accepted_ova(replay, UUID(replay.command["ova_export"]["export_id"]), replayed=True)

        require_live(vm)
        require_current(vm, body.expected_generation)
        node = await self._admission.ready_node(vm.node_id, CommandKind.OVA_EXPORT, CAPABILITY_STORAGE_ADMIN)
        await self._management.require_stopped(vm)

        disk_specs = await self._ova_disk_specs(vm)
        export = OvaExport(
            project_id=project_id,
            vm_id=vm.id,
            node_id=node.id,
            name=body.name,
            filename=f"{body.name}.ova",
            state="QUEUED",
        )
        await self._ops.add_ova_export(export)

        spec = OvaExportSpec(
            export_id=export.id,
            vm_name=body.name,
            vcpus=vm.vcpus,
            memory_mib=max(64, vm.memory_bytes // (1 << 20)),
            disks=disk_specs,
        )
        task = await self._admission.queue(vm, node, TaskIntent(CommandKind.OVA_EXPORT, spec))
        self._admission.record(task, task_request)
        return _accepted_ova(task, export.id, replayed=False)

    async def stream_ova_export(
        self, project_id: UUID, vm_id: UUID, export_id: UUID
    ) -> tuple[str, AsyncIterator[bytes]]:
        """
        Open a chunked stream for a completed OVA archive from its host agent over mTLS.

        :param project_id: project UUID.
        :param vm_id: managed VM UUID.
        :param export_id: OVA export UUID.
        """
        export = await self._ops.get_ova_export(project_id, vm_id, export_id)
        if export is None or export.state != "READY":
            raise OvaExportNotFoundError(str(export_id))

        node = await self._support.require_storage_node(export.node_id)
        agent = self._support.require_agents()
        opener = getattr(agent, "open_ova_export_stream", None)
        if opener is not None:
            try:
                stream = await opener(node.endpoint, pin=node.certificate_sha256, export_id=export.id)
            except AgentError as error:
                raise NodeUnavailableError(str(error)) from error

            return export.filename, stream

        try:
            payload = await agent.read_ova_export(node.endpoint, pin=node.certificate_sha256, export_id=export.id)
        except AgentError as error:
            raise NodeUnavailableError(str(error)) from error

        async def _single_chunk() -> AsyncIterator[bytes]:
            """
            Yield a buffered archive payload when a stub agent lacks streaming support.

            :yields: The next byte chunk of the stream.
            """
            yield payload

        return export.filename, _single_chunk()

    async def delete_ova_export(self, project_id: UUID, vm_id: UUID, export_id: UUID) -> None:
        """
        Delete an OVA export record and remove any archive file on its agent.

        :param project_id: project UUID.
        :param vm_id: managed VM UUID.
        :param export_id: OVA export UUID.
        """
        export = await self._ops.get_ova_export(project_id, vm_id, export_id)
        if export is None:
            raise OvaExportNotFoundError(str(export_id))

        if self._support.agents is not None:
            node = await self._nodes.get(export.node_id)
            if node is not None and not node.revoked:
                await self._support.agents.delete_ova_export(
                    node.endpoint, pin=node.certificate_sha256, export_id=export.id
                )

        await self._ops.delete_ova_export(export)

    async def import_ova(
        self,
        project_id: UUID,
        stream: UploadStream[int],
        *,
        destination: PoolDestination | None = None,
    ) -> OvaImportView:
        """
        Parse an uploaded OVA tar archive via an agent libvirt pool or legacy backend store.

        :param project_id: project UUID.
        :param stream: uploaded OVA bytes and declared length.
        :param destination: optional host storage pool destination.
        """
        if destination is not None:
            return await self._pool_media.import_ova(project_id, destination, stream)

        store = self._support.require_store()
        if await self._projects.lock(project_id) is None:
            raise ProjectNotFoundError(str(project_id))

        temp_id = uuid4()
        ova_rel = f"work/ova-{temp_id}/upload.ova"
        extract_rel = f"work/ova-{temp_id}/extracted"
        try:
            await store.receive(ova_rel, stream.chunks, stream.declared_bytes)
            parsed = await asyncio.to_thread(parse_ova_archive, store.absolute(ova_rel), store.absolute(extract_rel))
            if parsed.disk_bytes > MAX_OVA_DISK_BYTES:
                raise OvaImportError("primary disk exceeds 1 GiB import cap")

            image_id = uuid4()
            source_rel = store.source_path(image_id, 0)
            store.prepare(str(Path(source_rel).parent))
            dest = store.absolute(source_rel)

            await asyncio.to_thread(shutil.move, parsed.disk_path, dest)
            await asyncio.to_thread(dest.chmod, 0o600)
        except (StoreError, ValueError, OSError) as error:
            raise OvaImportError(str(error)) from error
        finally:
            store.remove(f"work/ova-{temp_id}")

        image = ImageVersion(
            id=image_id,
            project_id=project_id,
            name=parsed.name,
            source_sha256=parsed.disk_sha256,
            source_bytes=parsed.disk_bytes,
            source_path=source_rel,
            state=ImageState.PENDING.value,
        )
        await self._images.add(image)

        disk_gib = max(1, min(1024, (parsed.disk_bytes + GIB - 1) // GIB))
        template = VmTemplate(
            project_id=project_id,
            name=f"{parsed.name}-template"[:128],
            image_version_id=image.id,
            vcpus=parsed.vcpus,
            memory_mib=parsed.memory_mib,
            disk_gib=disk_gib,
        )
        await self._templates.add(template)
        return OvaImportView(
            image_id=image.id,
            template_id=template.id,
            name=template.name,
            vcpus=template.vcpus,
            memory_mib=template.memory_mib,
            disk_gib=template.disk_gib,
            image_state=image.state,
        )

    async def _ova_disk_specs(self, vm: ManagedVm) -> list[BackupDiskSpec]:
        """
        Collect ordered ``root`` and ``data`` READY disk specs for OVA export.

        :param vm: managed VM.
        """
        disks = [d for d in await self._vms.disks(vm.id, state="READY") if d.role in ("root", "data")]
        if not disks:
            raise InvalidRequestError("VM has no READY root or data disks to export")

        specs: list[BackupDiskSpec] = []
        pool_cache: dict[UUID, UUID] = {}
        for disk in sorted(disks, key=lambda d: (0 if d.role == "root" else 1, d.slot)):
            if disk.pool_id not in pool_cache:
                pool = await self._storage.pool(disk.pool_id)
                if pool is None:
                    raise HostPoolNotFoundError(str(disk.pool_id))

                pool_cache[disk.pool_id] = pool.pool_uuid

            role = "root" if disk.role == "root" else "data"
            specs.append(
                BackupDiskSpec(
                    role=role,
                    slot=disk.slot,
                    storage_pool_uuid=pool_cache[disk.pool_id],
                    volume_name=disk.volume_name,
                )
            )

        return specs


def _accepted_ova(task: OperationTask, export_id: UUID, *, replayed: bool) -> OvaAccepted:
    """
    Build an ``OvaAccepted`` response from a queued ``OperationTask``.

    :param task: queued task row.
    :param export_id: OVA export UUID.
    :param replayed: idempotent replay flag.
    :return: An ``OvaAccepted`` response from a queued ``OperationTask``.
    """
    return OvaAccepted(
        task_id=task.id,
        export_id=export_id,
        vm_id=task.vm_id,
        generation=task.generation,
        status=task.status,
        replayed=replayed,
    )
