"""
Backend module tests for Slice 23 (Monitoring), Slice 24 (Automation & API tokens), and Slice 28 (Control-Plane HA).
"""

from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from compute_support import HOST, PROJECT, World, adopt_body, build_world, key
from harness import ORIGIN, Backend, LocalBackend

from virtbyte_backend.cli import _parser
from virtbyte_backend.domain.console_access import ConsoleCredentials, ConsoleWorker
from virtbyte_backend.domain.identity_inputs import MembershipAssignment
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.operations_ha import CapacityTotals, MeanUtilization, compute_capacity_forecast
from virtbyte_backend.domain.vm_ref import VmRef
from virtbyte_backend.schemas.backups import BackupCreate
from virtbyte_backend.schemas.snapshots import SnapshotCreate
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.console import ConsoleService
from virtbyte_backend.services.operations_ha import ClusterHaService, MonitoringService
from virtbyte_backend.services.operations_ha.scheduler import ScheduleDispatchers
from virtbyte_contracts.console import CAPABILITY_CONSOLE
from virtbyte_contracts.observation import NodeObservation

BASE = f"/api/v1/projects/{PROJECT}"


@pytest.fixture
async def world(local: LocalBackend, tmp_path: Path) -> AsyncIterator[World]:
    built = await build_world(local, tmp_path)
    yield built
    built.journal.close()


async def _csrf(local: LocalBackend) -> dict[str, str]:
    if local._token is None:
        local._token = (await local.browser.get("/auth/session")).json()["csrf_token"]
    return {"x-csrf-token": local._token or "", "origin": ORIGIN}


async def test_monitoring_metrics_alarms_logs_and_capacity(world: World) -> None:
    headers = await _csrf(world.local)

    # Create a threshold alarm rule with webhook and email notification
    rule_resp = await world.local.browser.post(
        "/api/v1/monitoring/alarms",
        json={
            "project_id": str(PROJECT),
            "name": "high-cpu",
            "target_kind": "node",
            "target_id": str(world.node_id),
            "metric": "cpu_percent",
            "operator": "gte",
            "threshold": 80.0,
            "webhook_url": "https://alerts.example.org/hook",
            "notify_email": "ops@example.org",
        },
        headers=headers,
    )
    assert rule_resp.status_code == 201
    rule_id = rule_resp.json()["id"]

    # Record a metric point via service with mock webhook transport to verify notification delivery
    delivered: list[dict[str, object]] = []

    def handle_webhook(request: httpx.Request) -> httpx.Response:
        import json

        delivered.append(json.loads(request.content))
        return httpx.Response(202, json={"ok": True})

    async with world.local.services.database.transaction() as session:
        mon = MonitoringService(session, world.local.clock, webhook_transport=httpx.MockTransport(handle_webhook))
        from virtbyte_backend.schemas.operations_ha import MetricSampleCreate

        _sample, triggered = await mon.ingest_metric(
            MetricSampleCreate(
                target_kind="node",
                target_id=world.node_id,
                cpu_percent=92.5,
                memory_used_bytes=4 << 30,
                memory_total_bytes=16 << 30,
                disk_read_bytes=1024,
                disk_write_bytes=2048,
                net_rx_bytes=4096,
                net_tx_bytes=8192,
            )
        )
    assert len(triggered) == 1
    assert triggered[0].notification_status == "webhook:sent,email:queued:ops@example.org"
    assert delivered and delivered[0]["rule"] == "high-cpu"

    history = await world.local.browser.get(f"/api/v1/monitoring/metrics/node/{world.node_id}")
    assert history.status_code == 200 and len(history.json()) == 1

    events = await world.local.browser.get(f"/api/v1/monitoring/alarm-events?rule_id={rule_id}")
    assert events.status_code == 200 and events.json()[0]["state"] == "FIRING"

    # Trigger compute event + search logs
    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    logs = await world.local.browser.get("/api/v1/monitoring/logs?q=adopt")
    assert logs.status_code == 200 and any(item["source"] == "compute" for item in logs.json())

    # Capacity planning endpoint + domain forecast saturation transition
    cap = await world.local.browser.get("/api/v1/monitoring/capacity")
    assert cap.status_code == 200 and "saturation_status" in cap.json()

    crit = compute_capacity_forecast(CapacityTotals(16, 15, 16 << 30, 15 << 30), MeanUtilization(91.0, 92.0))
    assert crit.saturation_status == "CRITICAL" and crit.estimated_remaining_small_vms == 0

    assert (
        await world.local.browser.delete(f"/api/v1/monitoring/alarms/{rule_id}", headers=headers)
    ).status_code == 204


async def test_automation_schedules_profiles_tokens_and_cli(world: World) -> None:
    headers = await _csrf(world.local)

    # 1) Create reusable VM and host profiles
    vm_prof = await world.local.browser.post(
        "/api/v1/automation/profiles",
        json={
            "kind": "vm",
            "name": "medium-web",
            "description": "2 vCPU / 4 GiB",
            "spec": {"vcpus": 2, "memory_mib": 4096},
        },
        headers=headers,
    )
    assert vm_prof.status_code == 201
    prof_id = vm_prof.json()["id"]
    profs = (await world.local.browser.get("/api/v1/automation/profiles?kind=vm")).json()
    assert any(p["id"] == prof_id for p in profs)

    # 2) Recurring scheduled task
    sched = await world.local.browser.post(
        f"/api/v1/automation/projects/{PROJECT}/schedules",
        json={"name": "nightly-meter", "action": "sample_usage", "cron_expr": "0 2 * * *", "payload": {}},
        headers=headers,
    )
    assert sched.status_code == 201
    sched_id = sched.json()["id"]

    run_now = await world.local.browser.post(
        f"/api/v1/automation/projects/{PROJECT}/schedules/{sched_id}/run",
        headers=headers,
    )
    assert run_now.status_code == 200 and run_now.json()["status"] == "TRIGGERED"

    # 3) Mint Bearer API token & authenticate mutating API call WITHOUT CSRF cookie
    tok_resp = await world.local.browser.post(
        "/api/v1/automation/tokens",
        json={"name": "terraform-ci", "platform_admin": True, "scopes": ["projects:write"], "expires_in_days": 30},
        headers=headers,
    )
    assert tok_resp.status_code == 201
    tok_data = tok_resp.json()
    raw_token = tok_data["plaintext_token"]
    assert raw_token.startswith("vb_")

    created_via_token = await world.local.browser.post(
        "/api/v1/projects",
        json={"name": "token-created-proj"},
        headers={"Authorization": f"Bearer {raw_token}"},
    )
    assert created_via_token.status_code == 201

    # Revoke token and verify rejection with 401
    del_tok = await world.local.browser.delete(f"/api/v1/automation/tokens/{tok_data['id']}", headers=headers)
    assert del_tok.status_code == 204
    revoked_attempt = await world.local.browser.get(
        "/api/v1/projects", headers={"Authorization": f"Bearer {raw_token}"}
    )
    assert revoked_attempt.status_code == 401

    # Cleanup
    assert (
        await world.local.browser.delete(f"/api/v1/automation/projects/{PROJECT}/schedules/{sched_id}", headers=headers)
    ).status_code == 204
    assert (
        await world.local.browser.delete(f"/api/v1/automation/profiles/{prof_id}", headers=headers)
    ).status_code == 204

    # CLI parser accepts api-token subcommands
    parsed = _parser().parse_args(["api-token", "create", "ci-bot", "--days", "7"])
    assert parsed.command == "api-token" and parsed.subaction == "create" and parsed.name == "ci-bot"


async def test_control_plane_ha_leader_election_and_cross_replica_console(world: World) -> None:
    headers = await _csrf(world.local)

    # Acquire leader via HTTP route for replica A
    acq = await world.local.browser.post("/api/v1/cluster/ha/acquire/collector", headers=headers)
    assert acq.status_code == 200
    status_a = acq.json()
    replica_a_id = UUID(status_a["this_backend_id"])
    assert any(
        lease["role"] == "collector" and lease["leader_id"] == str(replica_a_id) and lease["active"]
        for lease in status_a["leases"]
    )

    # Replica B tries to take active lease while unexpired -> denied; Replica A retains leadership
    replica_b_id = uuid4()
    async with world.local.services.database.transaction() as session:
        ha_b = ClusterHaService(session, world.local.clock, replica_b_id, console_secret="shared-cluster-key")
        assert await ha_b.try_acquire_leader("collector") is False

    # Replica A steps down cleanly; Replica B now wins leadership
    step_down = await world.local.browser.post("/api/v1/cluster/ha/step-down/collector", headers=headers)
    assert step_down.status_code == 200
    async with world.local.services.database.transaction() as session:
        ha_b = ClusterHaService(session, world.local.clock, replica_b_id, console_secret="shared-cluster-key")
        assert await ha_b.try_acquire_leader("collector") is True
        ha_view = await ha_b.status()
        assert ha_view.cross_replica_console_grants_enabled is True and len(ha_view.replicas) >= 2

    # Cross-replica HMAC console grant verification (Replica A issues -> Replica B redeems)
    await world.libvirt.start_domain(world.guest)
    obs = NodeObservation.model_validate(
        {
            "collected_at_unix_ms": int(world.local.clock().timestamp() * 1000),
            "capabilities": ["vm-actions-v1", CAPABILITY_CONSOLE],
            "host": HOST,
            "hypervisor": {
                "driver": "QEMU",
                "libvirt_version": 1,
                "hypervisor_version": 1,
                "vms": [
                    {
                        "uuid": str(world.guest),
                        "name": "web",
                        "state": "running",
                        "vcpus": 2,
                        "memory_bytes": 512 * (1 << 20),
                    }
                ],
            },
        }
    )
    await world.local.services.nodes.record_observation(world.node_id, obs)
    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    await world.engine.run_once()
    vm_id = UUID((await world.local.browser.get(f"{BASE}/vms")).json()["items"][0]["id"])

    shared_secret = "ha-console-shared-hmac"
    async with world.local.services.database.transaction() as session:
        admission = Admission(session, world.local.services.nodes.policy, world.local.clock)
        console_a = ConsoleService(
            session, admission, ConsoleWorker(world.local.clock, replica_a_id, secret=shared_secret)
        )
        granted = await console_a.grant(VmRef(PROJECT, vm_id), actor="local-operator", browser="browser-1")

    async with world.local.services.database.transaction() as session:
        admission = Admission(session, world.local.services.nodes.policy, world.local.clock)
        console_b = ConsoleService(
            session, admission, ConsoleWorker(world.local.clock, replica_b_id, secret=shared_secret)
        )
        redeemed = await console_b.attach(
            PROJECT, granted.session.id, ConsoleCredentials("local-operator", granted.ticket, "browser-1")
        )
        assert redeemed is not None and redeemed.redeemed_by_backend_id == replica_b_id


async def test_per_vm_telemetry_collection_alarms_and_project_isolation(world: World, backend: Backend) -> None:
    from virtbyte_backend.domain.operations_ha import compute_vm_cpu_percent
    from virtbyte_backend.domain.role_defaults import ROLE_VIEWER_ID
    from virtbyte_backend.repositories.nodes import NodeRepository

    assert compute_vm_cpu_percent(None, cpu_time_ns=5_000_000_000, sampled_at_unix_ms=1_000, vcpus=2) == 0.0
    # 10s wall clock with 2 vCPUs = 20 CPU-seconds capacity; 10s used -> 50.0%
    assert (
        compute_vm_cpu_percent(
            (1_000_000, 1_000_000_000), cpu_time_ns=11_000_000_000, sampled_at_unix_ms=1_010_000, vcpus=2
        )
        == 50.0
    )
    assert (
        compute_vm_cpu_percent((1_010_000, 11_000_000_000), cpu_time_ns=100, sampled_at_unix_ms=1_020_000, vcpus=2)
        == 0.0
    )

    await world.libvirt.start_domain(world.guest)
    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    await world.engine.run_once()
    vm_id = UUID((await world.local.browser.get(f"{BASE}/vms")).json()["items"][0]["id"])

    headers = await _csrf(world.local)
    vm_rule = await world.local.browser.post(
        "/api/v1/monitoring/alarms",
        json={
            "project_id": str(PROJECT),
            "name": "vm-high-cpu",
            "target_kind": "vm",
            "target_id": str(vm_id),
            "metric": "cpu_percent",
            "operator": "gte",
            "threshold": 45.0,
        },
        headers=headers,
    )
    assert vm_rule.status_code == 201
    vm_rule_id = vm_rule.json()["id"]

    cache: dict[UUID, tuple[int, int]] = {}
    for delta_s, cpu_ns, mem_used, rd_b, wr_b, rx_b, tx_b in (
        (0, 2_000_000_000, 256 * (1 << 20), 1024, 512, 2048, 1024),
        (10, 12_000_000_000, 320 * (1 << 20), 4096, 2048, 8192, 4096),
    ):
        ts_ms = (1_700_000_000 + delta_s) * 1000
        obs = NodeObservation.model_validate(
            {
                "collected_at_unix_ms": ts_ms,
                "capabilities": ["vm-actions-v1"],
                "host": HOST,
                "hypervisor": {
                    "driver": "QEMU",
                    "libvirt_version": 1,
                    "hypervisor_version": 1,
                    "vms": [
                        {
                            "uuid": str(world.guest),
                            "name": "web",
                            "state": "running",
                            "vcpus": 2,
                            "memory_bytes": 512 * (1 << 20),
                            "cpu_time_ns": cpu_ns,
                            "memory_used_bytes": mem_used,
                            "disk_read_bytes": rd_b,
                            "disk_write_bytes": wr_b,
                            "net_rx_bytes": rx_b,
                            "net_tx_bytes": tx_b,
                        }
                    ],
                },
            }
        )
        await world.local.services.nodes.record_observation(world.node_id, obs)
        async with world.local.services.database.transaction() as session:
            node = await NodeRepository(session).get(world.node_id)
            assert node is not None
            await MonitoringService(session, world.local.clock).record_node_telemetry(node, prev_vm_cpu=cache)

    vm_history = await world.local.browser.get(f"/api/v1/monitoring/metrics/vm/{vm_id}")
    assert vm_history.status_code == 200
    pts = vm_history.json()
    assert len(pts) == 2
    assert pts[0]["cpu_percent"] == 0.0
    assert pts[1]["cpu_percent"] == 50.0
    assert pts[1]["memory_used_bytes"] == 320 * (1 << 20)
    assert pts[1]["disk_read_bytes"] == 4096 and pts[1]["net_tx_bytes"] == 4096

    vm_events = await world.local.browser.get(f"/api/v1/monitoring/alarm-events?rule_id={vm_rule_id}")
    assert vm_events.status_code == 200 and len(vm_events.json()) == 1

    # Verify tenant isolation on GET /metrics/vm/{vm_id}
    outsider = backend.browser()
    try:
        await backend.sign_in(outsider, subject="outsider-mon", name="Outsider")
        denied = await outsider.get(f"/api/v1/monitoring/metrics/vm/{vm_id}")
        assert denied.status_code == 403
        user = next(u for u in await backend.services.identity.list_users() if u.subject == "outsider-mon")
        await backend.services.identity.set_member(user.id, PROJECT, MembershipAssignment(ROLE_VIEWER_ID), actor="t")
    finally:
        await outsider.aclose()


async def test_alert_hmac_smtp_cooldown_and_scheduler_snapshots_backups(world: World) -> None:

    from email.message import EmailMessage
    from uuid import uuid4

    from virtbyte_backend.models import ScheduledTask
    from virtbyte_backend.schemas.backups import BackupAccepted
    from virtbyte_backend.schemas.operations_ha import MetricSampleCreate
    from virtbyte_backend.schemas.snapshots import SnapshotAccepted
    from virtbyte_backend.services.operations_ha import AutomationService
    from virtbyte_backend.services.operations_ha.notifications import AlertDeliveryConfig, sign_webhook_payload

    headers = await _csrf(world.local)
    rule_resp = await world.local.browser.post(
        "/api/v1/monitoring/alarms",
        json={
            "project_id": str(PROJECT),
            "name": "hmac-smtp-alert",
            "target_kind": "node",
            "target_id": str(world.node_id),
            "metric": "cpu_percent",
            "operator": "gte",
            "threshold": 80.0,
            "webhook_url": "https://hooks.example.org/alert",
            "webhook_secret": "super-secret-key",
            "notify_email": "oncall@example.org",
            "cooldown_seconds": 300,
        },
        headers=headers,
    )
    assert rule_resp.status_code == 201
    rule_data = rule_resp.json()
    assert rule_data["has_webhook_secret"] is True and "webhook_secret" not in rule_data
    rule_id = UUID(rule_data["id"])

    # Exercise synthetic test endpoint
    test_resp = await world.local.browser.post(f"/api/v1/monitoring/alarms/{rule_id}/test", headers=headers)
    assert test_resp.status_code == 200 and "notification_status" in test_resp.json()

    webhook_calls: list[tuple[dict[str, str], bytes]] = []
    sent_emails: list[str] = []

    def handle_signed_hook(request: httpx.Request) -> httpx.Response:
        webhook_calls.append((dict(request.headers), bytes(request.content)))
        return httpx.Response(200)

    def fake_smtp(message: EmailMessage, config: AlertDeliveryConfig) -> None:
        _ = config
        sent_emails.append(str(message["To"]))

    cfg = AlertDeliveryConfig(
        smtp_host="smtp.example.org",
        smtp_port=587,
        transport=httpx.MockTransport(handle_signed_hook),
        smtp_sender=fake_smtp,
    )
    sample = MetricSampleCreate(
        target_kind="node",
        target_id=world.node_id,
        cpu_percent=95.0,
        memory_used_bytes=2 << 30,
        memory_total_bytes=8 << 30,
    )

    async with world.local.services.database.transaction() as session:
        mon = MonitoringService(session, world.local.clock, delivery_config=cfg)
        _, first = await mon.ingest_metric(sample)
        _, second = await mon.ingest_metric(sample)

    assert len(first) == 1 and first[0].notification_status == "webhook:sent,email:sent"
    assert len(second) == 0  # suppressed by 300s cooldown window
    assert sent_emails == ["oncall@example.org"]
    hdrs, raw_body = webhook_calls[0]
    ts = int(hdrs["x-virtbyte-timestamp"])
    assert hdrs["x-virtbyte-signature-256"] == sign_webhook_payload("super-secret-key", ts, raw_body)

    # Verify AutomationService.run_due_schedules queues snapshot & backup tasks and fires on_dispatched
    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    vm_id = UUID((await world.local.browser.get(f"{BASE}/vms")).json()["items"][0]["id"])
    snap_calls: list[tuple[UUID, UUID, bool]] = []
    backup_calls: list[tuple[UUID, UUID]] = []
    dispatched_wakes: list[bool] = []

    class _StubSnapshots:
        async def create(
            self,
            project_id: UUID,
            target_vm_id: UUID,
            *,
            body: SnapshotCreate,
            context: OperationContext,
        ) -> SnapshotAccepted:
            _ = (body.name, body.description, body.expected_generation, context, body.include_memory, body.quiesce)
            snap_calls.append((project_id, target_vm_id, body.live))
            return SnapshotAccepted(
                task_id=uuid4(),
                snapshot_id=uuid4(),
                vm_id=target_vm_id,
                task_url="/api/v1/tasks/1",
                replayed=False,
            )

    class _StubBackups:
        async def create(
            self,
            vm_ref: VmRef,
            *,
            body: BackupCreate,
            context: OperationContext,
        ) -> BackupAccepted:
            _ = (body.name, body.expected_generation, context, body.quiesce)
            backup_calls.append((vm_ref.project_id, vm_ref.vm_id))
            return BackupAccepted(
                task_id=uuid4(),
                backup_id=uuid4(),
                vm_id=vm_ref.vm_id,
                task_url="/api/v1/tasks/2",
                replayed=False,
            )

    async with world.local.services.database.transaction() as session:
        session.add_all(
            [
                ScheduledTask(
                    project_id=PROJECT,
                    vm_id=vm_id,
                    name="hourly-snap",
                    action="snapshot",
                    cron_expr="0 * * * *",
                    payload={"live": True},
                    next_run_at=world.local.clock() - timedelta(minutes=2),
                ),
                ScheduledTask(
                    project_id=PROJECT,
                    vm_id=vm_id,
                    name="nightly-backup",
                    action="backup",
                    cron_expr="0 3 * * *",
                    payload={},
                    next_run_at=world.local.clock() - timedelta(minutes=2),
                ),
            ]
        )
        await session.flush()

        ran = await AutomationService(session, world.local.clock).run_due_schedules(
            ScheduleDispatchers(snapshots=_StubSnapshots(), backups=_StubBackups()),
            on_dispatched=lambda: dispatched_wakes.append(True),
        )
        assert ran == 2

    assert snap_calls == [(PROJECT, vm_id, True)]
    assert backup_calls == [(PROJECT, vm_id)]
    assert dispatched_wakes == [True]
