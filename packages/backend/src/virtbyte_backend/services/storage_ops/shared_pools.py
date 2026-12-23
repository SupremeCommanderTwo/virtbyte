"""
Cluster-shared NFS (netfs) storage pool rollout, reconciliation, and canonical shared identity helpers.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.errors import InvalidRequestError, NodeUnavailableError
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.models import ManagedStoragePool, Node
from virtbyte_backend.repositories.storage_ops import StorageOpsRepository
from virtbyte_backend.schemas.storage_ops import CreateStoragePoolRequest, ManagedStoragePoolView
from virtbyte_backend.services.storage_ops.port import StorageAgentPort
from virtbyte_contracts.agent import CAPABILITY_STORAGE_ADMIN
from virtbyte_contracts.storage import StoragePoolCreateSpec

__all__ = [
    "PoolDefinition",
    "apply_pool_on_node",
    "canonical_shared_key",
    "create_shared_cluster_pool",
    "delete_shared_cluster_pool",
    "reconcile_cluster_pools",
]


def canonical_shared_key(spec: StoragePoolCreateSpec) -> str | None:
    """
    Build a deterministic canonical identifier for a shared network pool backend export.

    :param spec: validated storage pool creation spec.
    :return: A deterministic canonical identifier for a shared network pool backend export.
    """
    if spec.pool_type != "netfs":
        return None

    host = (spec.source_host or "").strip().lower()
    path = "/" + "/".join(part for part in (spec.source_path or "").split("/") if part)
    port = spec.source_port or 2049
    return f"netfs://{host}:{port}{path}"


@dataclass(frozen=True, slots=True)
class PoolDefinition:
    """
    Libvirt pool definition and its managed cluster placement metadata.
    """

    spec: StoragePoolCreateSpec
    cluster_id: UUID | None
    shared_key: str | None
    now: datetime


async def apply_pool_on_node(
    ops: StorageOpsRepository,
    client: StorageAgentPort,
    node: Node,
    definition: PoolDefinition,
) -> ManagedStoragePoolView:
    """
    Define/start a libvirt pool on ``node`` and persist both managed and observed pool rows.

    :param ops: storage operations repository.
    :param client: mTLS agent client.
    :param node: target storage-admin capable host node.
    :param definition: pool definition and placement metadata.
    """
    spec = definition.spec
    try:
        result = await client.define_storage_pool(node.endpoint, pin=node.certificate_sha256, spec=spec)
    except AgentError as error:
        raise NodeUnavailableError(str(error)) from error

    source_cfg = spec.model_dump(
        include={"source_host", "source_port", "source_path", "source_name", "source_devices", "nfs_version"}
    )
    pool = ManagedStoragePool(
        node_id=node.id,
        cluster_id=definition.cluster_id,
        libvirt_uuid=result.uuid,
        name=result.name,
        pool_type=result.pool_type,
        target_path=result.target_path or spec.target_path,
        shared_key=definition.shared_key,
        source_config=source_cfg,
        autostart=spec.autostart,
        state="ACTIVE",
    )
    await ops.add_managed_pool(pool)
    await ops.upsert_observed_pool(node.id, result, shared_key=definition.shared_key, now=definition.now)
    return ManagedStoragePoolView.of(pool)


async def create_shared_cluster_pool(
    ops: StorageOpsRepository,
    client: StorageAgentPort,
    body: CreateStoragePoolRequest,
    clock: Clock | None,
) -> ManagedStoragePoolView:
    """
    Roll out a cluster-shared NFS pool with a uniform libvirt UUID across all eligible nodes.

    :param ops: storage operations repository.
    :param client: mTLS agent client.
    :param body: cluster-shared pool request.
    :param clock: optional UTC clock.
    """
    if body.cluster_id is None:
        raise InvalidRequestError("cluster_id is required for shared NFS pools")

    nodes = [
        node for node in await ops.list_cluster_nodes(body.cluster_id) if CAPABILITY_STORAGE_ADMIN in node.capabilities
    ]
    if not nodes:
        raise NodeUnavailableError("cluster has no online storage-admin capable nodes")

    shared_uuid = body.pool_uuid or uuid.uuid7()
    raw_spec = body.model_dump(exclude={"node_id", "cluster_id", "shared"})
    raw_spec["pool_uuid"] = shared_uuid
    spec = StoragePoolCreateSpec.model_validate(raw_spec)

    shared_key = canonical_shared_key(spec)
    now = clock() if clock is not None else datetime.now(UTC)
    created = [
        await apply_pool_on_node(ops, client, node, PoolDefinition(spec, body.cluster_id, shared_key, now))
        for node in nodes
    ]
    return created[0]


async def delete_shared_cluster_pool(
    ops: StorageOpsRepository,
    client: StorageAgentPort,
    node_map: dict[UUID, Node],
    anchor: ManagedStoragePool,
) -> None:
    """
    Undefine a cluster-shared NFS pool from all host nodes bound to its ``shared_key``.

    :param ops: storage operations repository.
    :param client: mTLS agent client.
    :param node_map: lookup map of candidate cluster nodes by UUID.
    :param anchor: reference managed pool row on one node.
    """
    if anchor.cluster_id is None or anchor.shared_key is None:
        return

    bindings = await ops.list_managed_by_shared_key(anchor.cluster_id, anchor.shared_key)
    for row in bindings:
        node = node_map.get(row.node_id)
        pool_uuid = row.libvirt_uuid
        if node is None or node.revoked:
            await ops.delete_managed_pool(row)
            continue

        if pool_uuid is not None:
            try:
                await client.delete_storage_pool(node.endpoint, pin=node.certificate_sha256, pool_uuid=pool_uuid)
            except AgentError as error:
                raise NodeUnavailableError(str(error)) from error

        await ops.delete_managed_pool(row)


async def reconcile_cluster_pools(
    ops: StorageOpsRepository,
    client: StorageAgentPort,
    cluster_id: UUID,
    clock: Clock | None,
) -> list[ManagedStoragePoolView]:
    """
    Ensure every storage-capable node in ``cluster_id`` has all cluster-shared NFS pools applied.

    :param ops: storage operations repository.
    :param client: mTLS agent client.
    :param cluster_id: target cluster UUID.
    :param clock: optional UTC clock.
    """
    existing = await ops.list_cluster_shared_pools(cluster_id)
    if not existing:
        return []

    templates: dict[str, ManagedStoragePool] = {}
    bound: set[tuple[UUID, str]] = set()
    for row in existing:
        if row.shared_key is None:
            continue

        bound.add((row.node_id, row.shared_key))
        templates.setdefault(row.shared_key, row)

    nodes = [node for node in await ops.list_cluster_nodes(cluster_id) if CAPABILITY_STORAGE_ADMIN in node.capabilities]
    now = clock() if clock is not None else datetime.now(UTC)
    applied: list[ManagedStoragePoolView] = []
    for shared_key, tmpl in templates.items():
        spec = _spec_from_template(tmpl)
        for node in nodes:
            if (node.id, shared_key) in bound:
                continue

            applied.append(
                await apply_pool_on_node(ops, client, node, PoolDefinition(spec, cluster_id, shared_key, now))
            )

    return applied


def _spec_from_template(tmpl: ManagedStoragePool) -> StoragePoolCreateSpec:
    """
    Reconstruct a ``StoragePoolCreateSpec`` from an existing shared ``ManagedStoragePool`` template.

    :param tmpl: template managed pool row.
    """
    cfg = tmpl.source_config
    return StoragePoolCreateSpec.model_validate(
        {
            "name": tmpl.name,
            "pool_type": tmpl.pool_type,
            "target_path": tmpl.target_path,
            "pool_uuid": tmpl.libvirt_uuid,
            "autostart": tmpl.autostart,
            "build_pool": False,
            "source_host": cfg.get("source_host"),
            "source_port": cfg.get("source_port"),
            "source_path": cfg.get("source_path"),
            "source_name": cfg.get("source_name"),
            "source_devices": cfg.get("source_devices", []),
            "nfs_version": cfg.get("nfs_version"),
        }
    )
