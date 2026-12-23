"""
Resolve local and remote artifacts during a task claim.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.agent.base import AgentAddress
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.models import ImageVersion, IsoImage, OperationTask
from virtbyte_backend.repositories.images import ImageRepository
from virtbyte_backend.repositories.isos import IsoRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.storage_ops import StorageOpsRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.workers.tasks.delivery import (
    CommandSender,
    Delivery,
    ExistingPool,
    ImageTransfer,
    LocalFile,
    PoolStreamRelay,
    RemoteVolume,
    RemoteVolumeSource,
    Unavailable,
)
from virtbyte_contracts.commands import CommandRequest

__all__ = ["resolve_image_transfer", "resolve_iso_transfer", "upload_artifact", "with_resolved_pools"]


async def resolve_image_transfer(
    session: AsyncSession, store: ImageStore | None, task: OperationTask, delivery: Delivery
) -> ImageTransfer | None:
    """
    Build the VM boot image transfer descriptor if provisioning uses an image.

    :param session: open DB session.
    :param store: optional configured backend image store.
    :param task: claimed task.
    :param delivery: claimed delivery.
    :return: The VM boot image transfer descriptor if provisioning uses an image.
    """
    spec = delivery.request.provision
    if spec is None or spec.image is None:
        return None

    vm = await ManagedVmRepository(session).get(task.vm_id)
    image_id = vm.image_version_id if vm is not None else None
    image = await ImageRepository(session).by_id(image_id) if image_id is not None else None
    return await _resolve_transfer(
        session, store, image, _ArtifactRequest(spec.image.sha256, spec.image.file_bytes, task.node_id, "image")
    )


async def resolve_iso_transfer(
    session: AsyncSession, store: ImageStore | None, delivery: Delivery, *, target_node_id: UUID | None = None
) -> ImageTransfer | None:
    """
    Build the ISO image transfer descriptor when ``PROVISION`` or ``CONFIGURE`` attaches an ISO.

    :param session: open DB session.
    :param store: optional configured backend image store.
    :param delivery: claimed delivery.
    :param target_node_id: target execution node UUID.
    :return: The ISO image transfer descriptor when ``PROVISION`` or ``CONFIGURE`` attaches an ISO.
    """
    iso_spec = None
    if delivery.request.provision is not None:
        iso_spec = delivery.request.provision.iso
    elif delivery.request.configure is not None:
        iso_spec = delivery.request.configure.iso

    if iso_spec is None:
        return None

    iso_row = await IsoRepository(session).get_iso_by_id(iso_spec.iso_id)
    return await _resolve_transfer(
        session, store, iso_row, _ArtifactRequest(iso_spec.sha256, iso_spec.file_bytes, target_node_id, "ISO")
    )


def with_resolved_pools(
    request: CommandRequest,
    image_transfer: ImageTransfer | None,
    iso_transfer: ImageTransfer | None,
) -> CommandRequest:
    """
    Rewrite image/ISO ``pool_uuid`` on ``request`` to the target node's matching shared pool UUID.

    :param request: claimed command request.
    :param image_transfer: resolved image transfer descriptor.
    :param iso_transfer: resolved ISO transfer descriptor.
    """
    img_pool = image_transfer.resolved_pool_uuid if isinstance(image_transfer, ExistingPool) else None
    iso_pool = iso_transfer.resolved_pool_uuid if isinstance(iso_transfer, ExistingPool) else None
    if img_pool is None and iso_pool is None:
        return request

    updates: dict[str, object] = {}
    if request.provision is not None:
        prov_updates: dict[str, object] = {}
        if img_pool is not None and request.provision.image is not None:
            prov_updates["image"] = request.provision.image.model_copy(update={"pool_uuid": img_pool})

        if iso_pool is not None and request.provision.iso is not None:
            prov_updates["iso"] = request.provision.iso.model_copy(update={"pool_uuid": iso_pool})

        if prov_updates:
            updates["provision"] = request.provision.model_copy(update=prov_updates)

    cfg = request.configure
    if cfg is not None and iso_pool is not None:
        iso_spec = cfg.iso
        if iso_spec is not None:
            updates["configure"] = cfg.model_copy(update={"iso": iso_spec.model_copy(update={"pool_uuid": iso_pool})})

    return request.model_copy(update=updates) if updates else request


async def upload_artifact(agents: CommandSender, endpoint: str, pin: bytes, transfer: ImageTransfer) -> None:
    """
    Ensure the agent has the artifact before sending the command.

    :param agents: pinned agent client.
    :param endpoint: agent origin URL.
    :param pin: pinned certificate digest.
    :param transfer: required artifact.
    """
    if isinstance(transfer, Unavailable):
        raise AgentError(transfer.reason)

    if isinstance(transfer, ExistingPool):
        return

    if isinstance(transfer, LocalFile):
        await agents.ensure_image(
            AgentAddress(endpoint, pin), sha256=transfer.sha256, source=transfer.source, size=transfer.size
        )
        return

    if not isinstance(agents, PoolStreamRelay):
        raise AgentError("cannot stream artifact between nodes")

    remote = transfer.remote
    relay = agents

    async def _stream() -> AsyncIterator[bytes]:
        """
        Yield the next item from the active stream.

        :yields: The next byte chunk of the stream.
        """
        async for chunk in await relay.open_pool_volume_stream(
            remote.endpoint, pin=remote.pin, pool_uuid=remote.pool_uuid, volume_name=remote.volume_name
        ):
            yield chunk

    await relay.ensure_image_stream(
        AgentAddress(endpoint, pin), sha256=transfer.sha256, size=transfer.size, chunks_factory=_stream
    )


@dataclass(frozen=True, slots=True)
class _ArtifactRequest:
    """
    Expected artifact bytes and their destination host.
    """

    sha256: str
    file_bytes: int
    target_node_id: UUID | None
    label: str


async def _resolve_transfer(
    session: AsyncSession,
    store: ImageStore | None,
    row: ImageVersion | IsoImage | None,
    request: _ArtifactRequest,
) -> ImageTransfer:
    """
    Select a local file, shared pool or authenticated remote source.

    :param session: claim transaction.
    :param store: backend artifact store.
    :param row: image or ISO record.
    :param request: expected artifact bytes and destination.
    :return: A local file, shared pool or authenticated remote source.
    """
    unavailable = Unavailable(f"the {request.label} artifact is not available on the backend or pool")
    if row is None:
        return unavailable

    if row.pool_uuid is not None and row.volume_name is not None:
        plan = await _resolve_pool_transfer(session, row, request)
        return plan or unavailable

    if store is None or not row.artifact_path:
        return unavailable

    return LocalFile(request.sha256, request.file_bytes, store.absolute(row.artifact_path))


async def _resolve_pool_transfer(
    session: AsyncSession, row: ImageVersion | IsoImage, request: _ArtifactRequest
) -> ImageTransfer | None:
    """
    Decide whether a pool-backed artifact is usable directly on the target or needs relay.

    :param session: open DB session.
    :param row: pool-backed artifact catalog row.
    :param request: expected artifact bytes and destination.
    """
    pool_uuid, volume_name = row.pool_uuid, row.volume_name
    if pool_uuid is None or volume_name is None:
        return None

    target_node_id = request.target_node_id
    source_node_id = row.node_id
    if target_node_id is not None:
        ops = StorageOpsRepository(session)
        local_pool = await ops.find_node_by_pool_uuid(target_node_id, pool_uuid)
        if local_pool is not None or target_node_id == source_node_id:
            return ExistingPool(pool_uuid)

        if source_node_id is not None:
            src_pool = await ops.get_pool_by_node_uuid(source_node_id, pool_uuid)
            if src_pool is not None and src_pool.shared_key is not None:
                local_shared = await ops.find_shared_pool_on_node(target_node_id, src_pool.shared_key)
                if local_shared is not None:
                    return ExistingPool(local_shared.pool_uuid)

    if source_node_id is None:
        return None

    src_node = await NodeRepository(session).get(source_node_id)
    if src_node is None or src_node.revoked:
        return None

    remote = RemoteVolumeSource(src_node.endpoint, src_node.certificate_sha256, pool_uuid, volume_name)
    return RemoteVolume(request.sha256, request.file_bytes, remote)
