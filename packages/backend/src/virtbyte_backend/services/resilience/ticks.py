"""
Periodic cluster HA offline-failover and automated DRS rebalance tick runner.
"""

import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Protocol
from uuid import UUID

from virtbyte_backend.domain.freshness import FreshnessPolicy, NodeFreshness, NodeStatus, status_of
from virtbyte_backend.domain.operation_context import AuditContext, OperationContext
from virtbyte_backend.models import Node
from virtbyte_backend.repositories.clusters import ClusterRepository
from virtbyte_backend.repositories.resilience import ResilienceRepository
from virtbyte_backend.schemas.resilience import DrsEvaluateResult, HaFailoverTriggerRequest
from virtbyte_contracts import VirtbyteError

__all__ = ["ClusterTick", "HaDrsOperations", "run_cluster_background_ticks"]

CLUSTER_TICK_PAGE_SIZE: Final[int] = 100
LOGGER = logging.getLogger(__name__)


class HaDrsOperations(Protocol):
    """
    Minimal cluster HA & DRS actions consumed by background tick loops.
    """

    async def trigger_ha_failover(
        self, cluster_id: UUID, body: HaFailoverTriggerRequest, *, audit: AuditContext
    ) -> object:
        """
        Execute HA host fencing and failover restarts.

        :param cluster_id: cluster UUID.
        :param body: failed node payload.
        :param audit: actor and request correlation ID.

        """

    async def evaluate_drs(self, cluster_id: UUID) -> DrsEvaluateResult:
        """
        Compute cluster imbalance and propose DRS recommendations.

        :param cluster_id: cluster UUID.
        :return: Cluster imbalance and propose DRS recommendations.
        """

    async def apply_drs_recommendation(self, cluster_id: UUID, rec_id: UUID, *, context: OperationContext) -> object:
        """
        Queue live migration for one DRS recommendation.

        :param cluster_id: cluster UUID.
        :param rec_id: recommendation UUID.
        :param context: actor, request correlation ID, and idempotency key.
        """


@dataclass(frozen=True, slots=True)
class ClusterTick:
    """
    Timestamp, node freshness thresholds and optional dispatch callback for a planning tick.
    """

    freshness: FreshnessPolicy
    now: datetime
    on_dispatched: Callable[[], None] | None = None


async def run_cluster_background_ticks(
    ops: HaDrsOperations,
    clusters_repo: ClusterRepository,
    repo: ResilienceRepository,
    tick: ClusterTick,
) -> None:
    """
    Run HA offline failover checks and DRS rebalance ticks across enabled clusters.

    :param ops: HA failover and DRS operations provider.
    :param clusters_repo: cluster repository for paging.
    :param repo: resilience policy and node repository.
    :param tick: current planning tick context.
    """
    after: UUID | None = None
    # layout-while: The next database page cursor is determined by the previous page.
    while True:
        clusters = await clusters_repo.page(after=after, limit=CLUSTER_TICK_PAGE_SIZE)
        if not clusters:
            break

        for cluster in clusters:
            await _run_cluster_tick(ops, repo, cluster.id, tick)

        if len(clusters) < CLUSTER_TICK_PAGE_SIZE:
            break

        after = clusters[-1].id


async def _run_cluster_tick(
    ops: HaDrsOperations,
    repo: ResilienceRepository,
    cluster_id: UUID,
    tick: ClusterTick,
) -> None:
    """
    Evaluate HA host monitoring and DRS rebalancing for one cluster.

    :param ops: HA/DRS actions provider.
    :param repo: resilience repository.
    :param cluster_id: cluster UUID.
    :param tick: current planning tick context.
    """
    policy = await repo.get_policy(cluster_id)
    if policy is None:
        return

    if policy.ha_enabled and policy.host_monitoring_enabled:
        for node in await repo.cluster_nodes(cluster_id):
            await _check_node_ha(ops, cluster_id, node, tick)

    if policy.drs_enabled:
        await _run_cluster_drs(ops, cluster_id, policy.drs_mode, on_dispatched=tick.on_dispatched)


async def _check_node_ha(ops: HaDrsOperations, cluster_id: UUID, node: Node, tick: ClusterTick) -> None:
    """
    Trigger HA failover when one non-maintenance cluster node enters OFFLINE state.

    :param ops: HA/DRS actions provider.
    :param cluster_id: cluster UUID.
    :param node: candidate host node.
    :param tick: current planning tick context.
    """
    if node.revoked or node.maintenance:
        return

    state = status_of(
        NodeFreshness(False, node.last_seen_at, bool(node.connection_error or node.host_error)),
        tick.now,
        tick.freshness,
    )
    if state is not NodeStatus.OFFLINE:
        return

    try:
        await ops.trigger_ha_failover(
            cluster_id,
            HaFailoverTriggerRequest(
                failed_node_id=node.id,
                reason="collector host monitoring offline",
                dry_run=False,
            ),
            audit=AuditContext("system:ha", f"ha:{node.id}:{int(tick.now.timestamp())}"),
        )
    except VirtbyteError:
        LOGGER.warning("HA failover tick skipped for node %s in cluster %s", node.id, cluster_id, exc_info=True)


async def _run_cluster_drs(
    ops: HaDrsOperations,
    cluster_id: UUID,
    drs_mode: str,
    *,
    on_dispatched: Callable[[], None] | None = None,
) -> None:
    """
    Evaluate DRS and optionally auto-apply recommendations in ``fully_automated`` mode.

    :param ops: HA/DRS actions provider.
    :param cluster_id: cluster UUID.
    :param drs_mode: configured DRS automation mode.
    :param on_dispatched: optional callback invoked when migrations are queued.
    """
    try:
        result = await ops.evaluate_drs(cluster_id)
    except VirtbyteError:
        LOGGER.warning("DRS evaluation failed for cluster %s", cluster_id, exc_info=True)
        return

    if drs_mode != "fully_automated":
        return

    applied = 0
    for rec in result.recommendations:
        with contextlib.suppress(VirtbyteError):
            await ops.apply_drs_recommendation(
                cluster_id, rec.id, context=OperationContext("system:drs", f"drs:{rec.id}", f"drs-{rec.id}")
            )
            applied += 1

    if applied > 0 and on_dispatched is not None:
        on_dispatched()
