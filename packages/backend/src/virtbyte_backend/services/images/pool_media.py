"""
Helpers for streaming boot disk images to and from libvirt storage pool volumes on host agents.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.images import ImageState
from virtbyte_backend.domain.storage_transfer import PoolDestination, ResourceAttribution, UploadStream
from virtbyte_backend.errors import (
    ImageLimitError,
    ImageProjectMissingError,
    ImageStateError,
    InvalidRequestError,
    NodeNotFoundError,
    NodeUnavailableError,
    OvaImportError,
    ProjectNotFoundError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.agent.base import AgentAddress
from virtbyte_backend.models import ImageVersion, Node, VmTemplate
from virtbyte_backend.repositories.audit import AuditRepository
from virtbyte_backend.repositories.images import ImageRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.projects import ProjectRepository
from virtbyte_backend.repositories.templates import TemplateRepository
from virtbyte_backend.schemas.images import ImageUrlPullRequest, ImageView
from virtbyte_backend.schemas.storage_ops import OvaImportView
from virtbyte_backend.services.images.workflow import publish_image_metadata
from virtbyte_contracts.agent import CAPABILITY_STORAGE_ADMIN
from virtbyte_contracts.storage import PoolUrlPullSpec, VolumeUploadSpec

if TYPE_CHECKING:
    from virtbyte_backend.services.storage_ops.port import StorageAgentPort

__all__ = ["ImagePoolLimits", "PoolMediaCoordinator", "require_storage_node", "safe_image_volume_name"]


@dataclass(frozen=True, slots=True)
class ImagePoolLimits:
    """
    Maximum image versions and reserved bytes per project.
    """

    max_versions: int
    max_reserved_bytes: int


class PoolMediaCoordinator:
    """
    Import, upload and delete pool-backed artifacts using a request-scoped session and agent.
    """

    def __init__(self, session: AsyncSession, agents: StorageAgentPort | None) -> None:
        """
        Initialize pool artifact operations.

        :param session: database session shared with the caller.
        :param agents: mTLS agent client, if configured.
        """
        self._nodes = NodeRepository(session)
        self._projects = ProjectRepository(session)
        self._images = ImageRepository(session)
        self._templates = TemplateRepository(session)
        self._audit = AuditRepository(session)

        self._agents = agents

    async def upload_image(
        self, image: ImageVersion, upload: UploadStream[int | None], *, expected_epoch: int | None = None
    ) -> ImageView:
        """
        Stream image bytes to the host agent for validation and pool upload.

        :param image: locked image version targeting a libvirt pool.
        :param upload: request stream and declared length.
        :param expected_epoch: optional fenced claim epoch.
        """
        if image.state not in (ImageState.UPLOADING, ImageState.FAILED):
            raise ImageStateError(image.state)

        if expected_epoch is not None and image.claim_epoch != expected_epoch:
            raise InvalidRequestError("upload lease was superseded")

        if upload.declared_bytes is None or upload.declared_bytes != image.source_bytes:
            image.lease_until = None
            image.state = ImageState.FAILED.value
            image.error_code = "size_mismatch"
            return ImageView.of(image)

        node_id, pool_uuid, volume_name = image.node_id, image.pool_uuid, image.volume_name
        if node_id is None or pool_uuid is None:
            raise InvalidRequestError("image version is missing libvirt pool location")

        if volume_name is None:
            raise InvalidRequestError("image version is missing libvirt pool location")

        if self._agents is None:
            raise NodeUnavailableError("agent communication is not configured")

        node = await require_storage_node(self._nodes, node_id)
        image.lease_until = None
        try:
            result = await self._agents.upload_pool_volume_content(
                AgentAddress(node.endpoint, node.certificate_sha256),
                VolumeUploadSpec(
                    pool_uuid,
                    volume_name,
                    image.source_bytes,
                    fmt="qcow2",
                    expected_sha256=image.source_sha256,
                    validate_image=True,
                ),
                upload.chunks,
            )
        except AgentError as error:
            image.state = ImageState.FAILED.value
            image.error_code = "validation_failed"
            raise InvalidRequestError(str(error)) from error

        publish_image_metadata(image, result)
        return ImageView.of(image)

    async def delete_image(self, image: ImageVersion) -> None:
        """
        Delete a pool-backed image volume from its host agent.

        :param image: image version with pool location.
        """
        if image.pool_uuid is None or image.volume_name is None:
            return

        strict = image.state == ImageState.READY.value
        if image.node_id is None:
            if strict:
                raise InvalidRequestError("pool-backed image is missing node_id")

            return

        if self._agents is None:
            if strict:
                raise NodeUnavailableError("agent communication is not configured")

            return

        try:
            node = await require_storage_node(self._nodes, image.node_id)
            await self._agents.delete_pool_volume(
                AgentAddress(node.endpoint, node.certificate_sha256),
                pool_uuid=image.pool_uuid,
                volume_name=image.volume_name,
            )
        except (AgentError, NodeNotFoundError, NodeUnavailableError) as error:
            missing_volume = "404" in str(error) or "not found" in str(error).lower()
            if strict and not missing_volume:
                raise InvalidRequestError(str(error)) from error

    async def pull_image(
        self, project_id: UUID, body: ImageUrlPullRequest, attribution: ResourceAttribution, limits: ImagePoolLimits
    ) -> ImageView:
        """
        Ask a host agent to pull an image URL into a pool and record its READY version.

        :param project_id: owning project UUID.
        :param body: source URL, target pool and optional digest bounds.
        :param attribution: actor and resource owner.
        :param limits: project image version and byte quotas.
        """
        if await self._projects.lock(project_id) is None:
            raise ImageProjectMissingError(str(project_id))

        count, reserved = await self._images.reservations(project_id)
        if count + 1 > limits.max_versions:
            raise ImageLimitError("too many image versions in the project")

        if reserved + (body.expected_bytes or 0) > limits.max_reserved_bytes:
            raise ImageLimitError("too many reserved bytes in the project")

        if self._agents is None:
            raise NodeUnavailableError("agent communication is not configured")

        node = await require_storage_node(self._nodes, body.node_id)
        volume_name = body.volume_name or safe_image_volume_name(body.name)
        spec = PoolUrlPullSpec(
            source_url=body.source_url,
            volume_name=volume_name,
            media_kind="image",
            expected_sha256=body.expected_sha256,
            expected_bytes=body.expected_bytes,
        )
        try:
            result = await self._agents.pull_pool_volume_from_url(
                node.endpoint, pin=node.certificate_sha256, pool_uuid=body.pool_uuid, spec=spec
            )
        except AgentError as error:
            raise InvalidRequestError(str(error)) from error

        image = ImageVersion(
            project_id=project_id,
            owner_user_id=attribution.owner_user_id,
            name=body.name,
            source_sha256=result.sha256,
            source_bytes=result.file_bytes,
            sha256=result.sha256,
            file_bytes=result.file_bytes,
            virtual_bytes=result.virtual_bytes or result.file_bytes,
            source_format=result.source_format,
            node_id=body.node_id,
            pool_uuid=body.pool_uuid,
            volume_name=result.volume.name,
            state=ImageState.READY.value,
        )
        await self._images.add(image)
        self._audit.identity_event(actor=attribution.actor, action="image.pull_url", project_id=project_id)
        return ImageView.of(image)

    async def import_ova(
        self, project_id: UUID, destination: PoolDestination, stream: UploadStream[int]
    ) -> OvaImportView:
        """
        Stream an OVA to the agent for extraction, validation and pool storage.

        :param project_id: owning project UUID.
        :param destination: host and libvirt storage pool.
        :param stream: incoming OVA bytes and declared length.
        """
        if await self._projects.lock(project_id) is None:
            raise ProjectNotFoundError(str(project_id))

        if self._agents is None:
            raise NodeUnavailableError("agent communication is not configured")

        node = await require_storage_node(self._nodes, destination.node_id)
        image_id = uuid4()
        target_vol = destination.volume_name or f"ova-{image_id.hex[:12]}.qcow2"
        try:
            imported = await self._agents.import_ova_to_pool(
                AgentAddress(node.endpoint, node.certificate_sha256),
                pool_uuid=destination.pool_uuid,
                volume_name=target_vol,
                stream=stream,
            )
        except AgentError as error:
            raise OvaImportError(str(error)) from error

        upload = imported.upload
        image = ImageVersion(
            id=image_id,
            project_id=project_id,
            name=imported.vm_name,
            source_sha256=upload.sha256,
            source_bytes=upload.file_bytes,
            sha256=upload.sha256,
            file_bytes=upload.file_bytes,
            virtual_bytes=upload.virtual_bytes or upload.file_bytes,
            source_format=upload.source_format,
            node_id=destination.node_id,
            pool_uuid=destination.pool_uuid,
            volume_name=upload.volume.name,
            state=ImageState.READY.value,
        )
        await self._images.add(image)

        disk_bytes = upload.virtual_bytes or upload.file_bytes
        gib = 1 << 30
        disk_gib = max(1, min(1024, (disk_bytes + gib - 1) // gib))

        template = VmTemplate(
            project_id=project_id,
            name=f"{imported.vm_name}-template"[:128],
            image_version_id=image.id,
            vcpus=imported.vcpus,
            memory_mib=imported.memory_mib,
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


async def require_storage_node(nodes: NodeRepository, node_id: UUID) -> Node:
    """
    Verify ``node_id`` exists, is not revoked, and advertises ``CAPABILITY_STORAGE_ADMIN``.

    :param nodes: node repository.
    :param node_id: host node UUID.
    """
    node = await nodes.get(node_id)
    if node is None:
        raise NodeNotFoundError(str(node_id))

    if node.revoked or CAPABILITY_STORAGE_ADMIN not in node.capabilities:
        raise NodeUnavailableError(f"node {node.name} does not advertise {CAPABILITY_STORAGE_ADMIN}")

    return node


def safe_image_volume_name(raw_name: str) -> str:
    """
    Convert an image display name into a valid ``.qcow2`` libvirt volume filename.

    :param raw_name: user-supplied image name.
    """
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", raw_name.strip()).strip(".-") or "image"
    if not stem.lower().endswith((".qcow2", ".img", ".raw")):
        stem = f"{stem[:118]}.qcow2"

    return stem[:128]
