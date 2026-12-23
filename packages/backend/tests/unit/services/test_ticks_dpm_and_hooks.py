"""
Unit tests for ``collector_hooks``, ``resilience.ticks``, and ``ProactiveDpmService``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from virtbyte_backend.collector_hooks import CollectorHooks, CollectorHookSettings
from virtbyte_backend.db import Database
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.errors import ClusterNotFoundError, InvalidRequestError, NodeNotFoundError
from virtbyte_backend.models import (
    Cluster,
    ClusterResiliencePolicy,
    HostPowerState,
    Node,
)
from virtbyte_backend.repositories.clusters import ClusterRepository
from virtbyte_backend.repositories.resilience import ResilienceRepository
from virtbyte_backend.schemas.proactive_dpm import ProactiveHealthSignalRequest
from virtbyte_backend.schemas.resilience import DrsEvaluateResult, DrsRecommendationView
from virtbyte_backend.services.operations_ha.notifications import AlertDeliveryConfig
from virtbyte_backend.services.provisioning.placement import PlacementPolicy
from virtbyte_backend.services.resilience.proactive_dpm import ProactiveDpmService
from virtbyte_backend.services.resilience.ticks import (
    ClusterTick,
    _check_node_ha,
    _run_cluster_drs,
    run_cluster_background_ticks,
)
from virtbyte_contracts.resilience import HostFenceResult


async def test_collector_hooks_and_cluster_ticks(database_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    clock = lambda: now  # noqa: E731
    policy = FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=60))
    cluster_id, node_offline, node_online = uuid4(), uuid4(), uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="c-ticks"))
            await session.flush()
            session.add(
                ClusterResiliencePolicy(
                    cluster_id=cluster_id,
                    ha_enabled=True,
                    host_monitoring_enabled=True,
                    drs_enabled=True,
                    drs_mode="fully_automated",
                    proactive_ha_enabled=True,
                    proactive_ha_mode="evacuate",
                )
            )
            session.add_all(
                [
                    Node(
                        id=node_offline,
                        cluster_id=cluster_id,
                        name="n-off",
                        endpoint="https://10.0.0.1:8443",
                        certificate_sha256=b"a" * 32,
                        last_seen_at=now - timedelta(minutes=10),
                        connection_error="timeout",
                    ),
                    Node(
                        id=node_online,
                        cluster_id=cluster_id,
                        name="n-on",
                        endpoint="https://10.0.0.2:8443",
                        certificate_sha256=b"b" * 32,
                        last_seen_at=now,
                        host={"logical_cpus": 8, "memory_total_bytes": 16 << 30},
                    ),
                ]
            )

        wake_calls: list[int] = []
        hooks = CollectorHooks(
            db,
            SimpleNamespace(
                fence_host=AsyncMock(
                    return_value=HostFenceResult(fenced=True, mode="shutdown", stopped_vms=[], message="ok")
                )
            ),  # type: ignore[arg-type]
            CollectorHookSettings(
                placement=PlacementPolicy(freshness=policy, require_kvm=False),
                clock=clock,
                event_retention=timedelta(days=7),
                delivery=AlertDeliveryConfig(),
            ),
            lambda: wake_calls.append(1),
        )

        # Resilience background ticks unit test: HA failover + fully_automated DRS + error suppression
        dispatched: list[int] = []
        failovers: list[UUID] = []
        drs_applied: list[UUID] = []
        rec_id = uuid4()

        class _FakeOps:
            async def trigger_ha_failover(self, cid: UUID, body: object, *, audit: object) -> object:
                _ = (body, audit)
                failovers.append(cid)
                if len(failovers) == 1:
                    raise InvalidRequestError("cooldown")
                return None

            async def evaluate_drs(self, cid: UUID) -> DrsEvaluateResult:
                _ = cid
                return DrsEvaluateResult(
                    cluster_id=cluster_id,
                    current_imbalance_percent=40.0,
                    recommendations=[
                        DrsRecommendationView(
                            id=rec_id,
                            cluster_id=cluster_id,
                            vm_id=uuid4(),
                            source_node_id=node_offline,
                            target_node_id=node_online,
                            reason="balance",
                            imbalance_before=0.4,
                            imbalance_after=0.1,
                            status="PENDING",
                            migration_id=None,
                            created_at=now,
                            applied_at=None,
                        )
                    ],
                )

            async def apply_drs_recommendation(self, cid: UUID, rid: UUID, *, context: object) -> object:
                _ = (cid, context)
                drs_applied.append(rid)
                return None

        async with db.transaction() as session:
            tick = ClusterTick(freshness=policy, now=now, on_dispatched=lambda: dispatched.append(1))
            await run_cluster_background_ticks(
                _FakeOps(), ClusterRepository(session), ResilienceRepository(session), tick
            )
            assert cluster_id in failovers and rec_id in drs_applied and dispatched == [1]

            # Maint / revoked / online nodes skipped by _check_node_ha
            await _check_node_ha(
                _FakeOps(),
                cluster_id,
                Node(
                    id=uuid4(),
                    cluster_id=cluster_id,
                    name="m",
                    endpoint="e",
                    certificate_sha256=b"c" * 32,
                    maintenance=True,
                ),
                tick,
            )
            # DRS evaluation error handled gracefully
            bad_ops = SimpleNamespace(evaluate_drs=AsyncMock(side_effect=InvalidRequestError("err")))
            await _run_cluster_drs(bad_ops, cluster_id, "fully_automated")

        hooks._prev_vm_cpu[uuid4()] = (1, 1)
        await hooks.housekeeping_round()
        await hooks.after_poll_hooks(node_online)

        # Proactive HA + DPM service coverage
        async with db.transaction() as session:
            dpm = ProactiveDpmService(session, policy, clock)
            with pytest.raises(ClusterNotFoundError):
                await dpm.list_health_events(uuid4())

            lifecycle = SimpleNamespace(
                evacuate=AsyncMock(
                    return_value=SimpleNamespace(drained_vms=[uuid4()], remaining_running=[], maintenance_ready=True)
                ),
                set_maintenance=AsyncMock(),
            )
            with pytest.raises(NodeNotFoundError):
                await dpm.report_health_signal(
                    cluster_id,
                    ProactiveHealthSignalRequest(
                        node_id=uuid4(), signal_source="host_error", severity="warning", summary="fan"
                    ),
                    lifecycle=lifecycle,  # type: ignore[arg-type]
                    audit=AuditContext("op", "r1"),
                )

            ev = await dpm.report_health_signal(
                cluster_id,
                ProactiveHealthSignalRequest(
                    node_id=node_online, signal_source="agent_smart", severity="critical", summary="ecc errors"
                ),
                lifecycle=lifecycle,  # type: ignore[arg-type]
                audit=AuditContext("op", "r1"),
            )
            assert ev.evacuated_vms == 1
            assert len(await dpm.list_health_events(cluster_id)) == 1
            assert len(await dpm.list_power_states(cluster_id)) == 2
            await dpm.evaluate_dpm(cluster_id, audit=AuditContext("op", "r2"))
            await dpm.list_recommendations(cluster_id)

            # Force a pending DPM recommendation for apply & dismiss
            from virtbyte_backend.models import DpmRecommendation

            r_standby = DpmRecommendation(
                cluster_id=cluster_id,
                node_id=node_online,
                action="enter_standby",
                status="PENDING",
                reason="low load",
                cluster_load_percent=10.0,
                migrations_planned=0,
            )
            r_wake = DpmRecommendation(
                cluster_id=cluster_id,
                node_id=node_online,
                action="wake_host",
                status="PENDING",
                reason="high load",
                cluster_load_percent=90.0,
                migrations_planned=0,
            )
            session.add_all([r_standby, r_wake])
            await session.flush()

            applied = await dpm.apply_recommendation(
                cluster_id,
                r_standby.id,
                lifecycle=lifecycle,  # type: ignore[arg-type]
                audit=AuditContext("op", "r3"),
            )
            assert applied.status == "APPLIED"
            dismissed = await dpm.dismiss_recommendation(cluster_id, r_wake.id)
            assert dismissed.status == "DISMISSED"
            with pytest.raises(InvalidRequestError):
                await dpm.dismiss_recommendation(cluster_id, r_wake.id)
            with pytest.raises(InvalidRequestError):
                await dpm.apply_recommendation(
                    cluster_id,
                    r_wake.id,
                    lifecycle=lifecycle,  # type: ignore[arg-type]
                    audit=AuditContext("op", "r4"),
                )

            row = await session.get(HostPowerState, node_online)
            assert row is not None and row.power_state == "standby"
        _ = monkeypatch
    finally:
        await db.dispose()
