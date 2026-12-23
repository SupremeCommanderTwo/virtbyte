"""
Unit tests covering remaining domain logic, fault tolerance, security/bonds, notifications, and agent transport.
"""

from __future__ import annotations

import base64
import smtplib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import update

from virtbyte_backend.db import Database
from virtbyte_backend.domain.enterprise import (
    BillingRates,
    BillingWindow,
    MembershipAccess,
    ObjectAcl,
    UsagePoint,
    compute_showback,
    evaluate_object_access,
    parse_saml_response,
    serialize_audit_csv,
)
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.operations_ha import (
    CapacityTotals,
    MeanUtilization,
    alarm_triggered,
    compute_capacity_forecast,
    metric_value,
    valid_webhook_url,
)
from virtbyte_backend.domain.sdrs import AffinityRuleFact, DiskPlacement, PoolMetrics
from virtbyte_backend.domain.sdrs_planner import SdrsOptions, recommend_sdrs_moves
from virtbyte_backend.errors import (
    InvalidRequestError,
    NetworkingConflictError,
    NodeUnavailableError,
    PlacementRefusedError,
    ProjectNotFoundError,
    SecurityGroupNotFoundError,
    VirtualNetworkNotFoundError,
)
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.agent.transport import _response_detail, check_stream_status, error_summary
from virtbyte_backend.models import Cluster, ManagedVm, Node, OperationTask, Project
from virtbyte_backend.schemas.networking import HostBondCreate, SecurityGroupCreate
from virtbyte_backend.schemas.resilience import FaultToleranceEnableRequest, FaultToleranceFailoverRequest
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.networking.security_bonds import SecurityAndBondCoordinator
from virtbyte_backend.services.operations_ha.notifications import AlertDeliveryConfig, _send_smtp_blocking
from virtbyte_backend.services.resilience.fault_tolerance import FaultToleranceCoordinator
from virtbyte_contracts.agent import CAPABILITY_FAULT_TOLERANCE, CAPABILITY_NETWORK_ADMIN, CAPABILITY_VM_ACTIONS
from virtbyte_contracts.networking import HostBondResult, SecurityRuleSpec


def test_domain_sdrs_operations_ha_enterprise_and_transport_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. SDRS planner: maintenance evacuation, VMDK & VM anti-affinity, and balance
    node_id = uuid4()
    p1, p2, p3 = uuid4(), uuid4(), uuid4()
    vm1, vm2 = uuid4(), uuid4()
    pools = [
        PoolMetrics(p1, node_id, "maint", "dir", 100 << 30, 20 << 30, 0, maintenance_mode=True),
        PoolMetrics(p2, node_id, "busy", "dir", 100 << 30, 10 << 30, 0, maintenance_mode=False),
        PoolMetrics(p3, node_id, "free", "dir", 100 << 30, 90 << 30, 0, maintenance_mode=False),
    ]
    disks = [
        DiskPlacement(uuid4(), vm1, node_id, p1, 10 << 30, "d-maint.qcow2"),
        DiskPlacement(uuid4(), vm1, node_id, p2, 10 << 30, "d-vm1-a.qcow2"),
        DiskPlacement(uuid4(), vm1, node_id, p2, 10 << 30, "d-vm1-b.qcow2"),
        DiskPlacement(uuid4(), vm2, node_id, p2, 10 << 30, "d-vm2-a.qcow2"),
    ]
    rules = [
        AffinityRuleFact("vmdk_anti_affinity", (vm1,), enabled=True),
        AffinityRuleFact("vm_anti_affinity", (vm1, vm2), enabled=True),
        AffinityRuleFact("vm_anti_affinity", (vm1,), enabled=False),
    ]
    moves = recommend_sdrs_moves(pools, disks, rules, SdrsOptions(utilization_threshold_pct=80, max_imbalance_pct=15))
    assert len(moves) >= 1

    # 2. domain/operations_ha helpers
    sample = SimpleNamespace(
        cpu_percent=50.0,
        memory_used_bytes=2 << 30,
        memory_total_bytes=4 << 30,
        disk_read_bytes=100,
        disk_write_bytes=50,
        net_rx_bytes=10,
        net_tx_bytes=20,
    )
    assert metric_value("cpu_percent", sample) == 50.0
    assert metric_value("memory_percent", sample) == 50.0
    assert metric_value("disk_bytes", sample) == 150.0
    assert metric_value("net_bytes", sample) == 30.0
    assert alarm_triggered("gt", 10, 5) is True
    assert alarm_triggered("gte", 5, 5) is True
    assert alarm_triggered("lt", 3, 5) is True
    assert alarm_triggered("lte", 5, 5) is True
    assert valid_webhook_url("https://hooks.example.com/a") is True
    assert valid_webhook_url("ftp://bad") is False

    assert (
        compute_capacity_forecast(CapacityTotals(10, 2, 100 << 30, 10 << 30), MeanUtilization(20, 20)).saturation_status
        == "HEALTHY"
    )
    assert (
        compute_capacity_forecast(CapacityTotals(10, 7, 100 << 30, 10 << 30), MeanUtilization(72, 20)).saturation_status
        == "WARNING"
    )
    assert (
        compute_capacity_forecast(CapacityTotals(10, 9, 100 << 30, 10 << 30), MeanUtilization(90, 90)).saturation_status
        == "CRITICAL"
    )

    # 3. domain/enterprise SAML/ACL/CSV/showback edge cases
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    for bad_saml, match in [
        ("!!!", "base64"),
        ("", "bounds"),
        (base64.b64encode(b"<!DOCTYPE x><a/>").decode("ascii"), "DTD"),
        (
            base64.b64encode(b"<samlp:Response xmlns:samlp='urn:oasis:names:tc:SAML:2.0:protocol'/>").decode("ascii"),
            "Assertion",
        ),
    ]:
        with pytest.raises(ValueError, match=match):
            parse_saml_response(bad_saml, expected_issuer="https://idp.test", now=now)

    assert (
        evaluate_object_access(
            "vm.view", MembershipAccess(True, frozenset(), False, "own"), ObjectAcl(frozenset(), frozenset())
        )
        is True
    )
    assert (
        evaluate_object_access(
            "vm.view",
            MembershipAccess(False, frozenset({"vm.view"}), False, "own"),
            ObjectAcl(frozenset(), frozenset()),
        )
        is False
    )
    assert (
        evaluate_object_access(
            "vm.view",
            MembershipAccess(False, frozenset(), False, "own"),
            ObjectAcl(frozenset(), frozenset({"vm.view"})),
        )
        is True
    )
    assert "=cmd" not in serialize_audit_csv(
        [{"timestamp": "t", "source": "s", "actor": "=cmd", "action": "a"}]
    ) or "'=cmd" in serialize_audit_csv([{"actor": "=cmd"}])

    empty_rep = compute_showback(
        uuid4(), [], BillingWindow(now, now + timedelta(hours=1)), BillingRates("USD", 2, 1, 1, 1)
    )
    assert empty_rep.total_cents == 0
    full_rep = compute_showback(
        uuid4(),
        [UsagePoint(now, 2, 2 << 30, 10 << 30, 5 << 30)],
        BillingWindow(now, now + timedelta(hours=2)),
        BillingRates("USD", 2, 1, 1, 1),
    )
    assert full_rep.total_cents > 0

    # 4. SMTP blocking sender (None, SSL, TLS)
    msg = EmailMessage()
    _send_smtp_blocking(msg, AlertDeliveryConfig(smtp_host=None))
    smtp_inst = MagicMock()
    smtp_ctx = MagicMock()
    smtp_ctx.__enter__.return_value = smtp_inst
    smtp_ctx.__exit__.return_value = False
    monkeypatch.setattr(smtplib, "SMTP_SSL", lambda *_a, **_kw: smtp_ctx)
    monkeypatch.setattr(smtplib, "SMTP", lambda *_a, **_kw: smtp_ctx)
    _send_smtp_blocking(
        msg, AlertDeliveryConfig(smtp_host="mail.test", smtp_use_ssl=True, smtp_username="u", smtp_password="p")
    )
    _send_smtp_blocking(
        msg, AlertDeliveryConfig(smtp_host="mail.test", smtp_use_tls=True, smtp_username="u", smtp_password="p")
    )
    assert smtp_inst.starttls.called and smtp_inst.send_message.call_count == 2

    # 5. transport error_summary & _response_detail
    req = httpx.Request("GET", "https://10.0.0.1/test")
    resp_400 = httpx.Response(400, json={"detail": "bad  input"}, request=req)
    resp_500 = httpx.Response(500, content=b"boom", request=req)
    resp_302 = httpx.Response(302, request=req)
    assert error_summary(httpx.HTTPStatusError("400", request=req, response=resp_400)) == "HTTP 400: bad input"
    assert "500" in error_summary(httpx.HTTPStatusError("500", request=req, response=resp_500))
    assert "302" in error_summary(httpx.HTTPStatusError("302", request=req, response=resp_302))
    assert "in time" in error_summary(httpx.ReadTimeout("timeout"))
    assert (
        error_summary(httpx.ConnectError("agent certificate does not match its pin"))
        == "agent certificate does not match its pin"
    )
    assert "secure connection" in error_summary(httpx.ConnectError("refused"))
    assert error_summary(httpx.HTTPError("other")) == "communication with the agent failed"
    assert _response_detail(httpx.Response(400, content=b"not-json", request=req)) is None
    assert _response_detail(httpx.Response(400, json=["list"], request=req)) is None


async def test_agent_transport_stream_and_fault_tolerance_and_security_bonds(database_url: str) -> None:
    req = httpx.Request("GET", "https://10.0.0.1/stream")

    class _FakeStream(httpx.AsyncByteStream):
        def __init__(self, body: bytes) -> None:
            self._body = body

        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield self._body

    bad_stream = httpx.Response(404, stream=_FakeStream(b'{"detail":"missing"}'), request=req)
    with pytest.raises(httpx.HTTPStatusError):
        await check_stream_status(bad_stream)

    db = Database(database_url)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    clock = lambda: now  # noqa: E731
    policy = FreshnessPolicy(suspect_after=timedelta(seconds=30), offline_after=timedelta(seconds=60))
    c1_id, c2_id, n1_id, n2_id, n3_id, project_id, vm_id = (uuid4() for _ in range(7))

    try:
        async with db.transaction() as session:
            session.add_all([Cluster(id=c1_id, name="c-ft1"), Cluster(id=c2_id, name="c-ft2")])
            session.add(Project(id=project_id, name="p-ft"))
            await session.flush()
            session.add_all(
                [
                    Node(
                        id=n1_id,
                        cluster_id=c1_id,
                        name="n-ft1",
                        endpoint="https://10.0.0.61:8443",
                        certificate_sha256=b"f" * 32,
                        capabilities=[CAPABILITY_VM_ACTIONS, CAPABILITY_FAULT_TOLERANCE, CAPABILITY_NETWORK_ADMIN],
                        last_seen_at=now,
                    ),
                    Node(
                        id=n2_id,
                        cluster_id=c1_id,
                        name="n-ft2",
                        endpoint="https://10.0.0.62:8443",
                        certificate_sha256=b"g" * 32,
                        capabilities=[CAPABILITY_VM_ACTIONS, CAPABILITY_FAULT_TOLERANCE, CAPABILITY_NETWORK_ADMIN],
                        last_seen_at=now,
                    ),
                    Node(
                        id=n3_id,
                        cluster_id=c2_id,
                        name="n-ft3",
                        endpoint="https://10.0.0.63:8443",
                        certificate_sha256=b"h" * 32,
                        capabilities=[CAPABILITY_VM_ACTIONS, CAPABILITY_FAULT_TOLERANCE],
                        last_seen_at=now,
                    ),
                ]
            )
            await session.flush()
            session.add(
                ManagedVm(
                    id=vm_id,
                    project_id=project_id,
                    node_id=n1_id,
                    libvirt_uuid=uuid4(),
                    name="vm-ft",
                    vcpus=2,
                    memory_bytes=1 << 30,
                    adopted=True,
                    origin="provisioned",
                )
            )

        # FaultToleranceCoordinator full lifecycle & validation branches
        async with db.transaction() as session:
            ft = FaultToleranceCoordinator(session, Admission(session, policy, clock), clock)
            assert await ft.get_fault_tolerance(project_id, uuid4()) is None
            assert await ft.get_fault_tolerance(uuid4(), vm_id) is None

            with pytest.raises(InvalidRequestError, match="experimental_colo"):
                await ft.enable_fault_tolerance(
                    project_id,
                    vm_id,
                    FaultToleranceEnableRequest(
                        secondary_node_id=n2_id, expected_generation=1, experimental_colo=False
                    ),
                    context=OperationContext("op", "r1", "ft-exp"),
                )
            with pytest.raises(PlacementRefusedError, match="differ from primary"):
                await ft.enable_fault_tolerance(
                    project_id,
                    vm_id,
                    FaultToleranceEnableRequest(secondary_node_id=n1_id, expected_generation=1, experimental_colo=True),
                    context=OperationContext("op", "r2", "ft-same"),
                )
            with pytest.raises(PlacementRefusedError, match="same cluster"):
                await ft.enable_fault_tolerance(
                    project_id,
                    vm_id,
                    FaultToleranceEnableRequest(secondary_node_id=n3_id, expected_generation=1, experimental_colo=True),
                    context=OperationContext("op", "r3", "ft-cluster"),
                )
            with pytest.raises(PlacementRefusedError, match="not active"):
                await ft.failover_fault_tolerance(
                    project_id,
                    vm_id,
                    FaultToleranceFailoverRequest(expected_generation=1),
                    context=OperationContext("op", "r4", "ft-noact"),
                )
            with pytest.raises(PlacementRefusedError, match="not configured"):
                await ft.disable_fault_tolerance(project_id, vm_id, context=OperationContext("op", "r5", "ft-nocfg"))

            en = await ft.enable_fault_tolerance(
                project_id,
                vm_id,
                FaultToleranceEnableRequest(secondary_node_id=n2_id, expected_generation=1, experimental_colo=True),
                context=OperationContext("op", "r6", "ft-en1"),
            )
            assert en.replayed is False
            en_rep = await ft.enable_fault_tolerance(
                project_id,
                vm_id,
                FaultToleranceEnableRequest(secondary_node_id=n2_id, expected_generation=1, experimental_colo=True),
                context=OperationContext("op", "r6", "ft-en1"),
            )
            assert en_rep.replayed is True
            assert (await ft.get_fault_tolerance(project_id, vm_id)) is not None

        async with db.transaction() as session:
            await session.execute(update(OperationTask).where(OperationTask.vm_id == vm_id).values(status="SUCCEEDED"))

        async with db.transaction() as session:
            ft = FaultToleranceCoordinator(session, Admission(session, policy, clock), clock)
            fo = await ft.failover_fault_tolerance(
                project_id,
                vm_id,
                FaultToleranceFailoverRequest(expected_generation=2),
                context=OperationContext("op", "r7", "ft-fo"),
            )
            assert fo.replayed is False

        async with db.transaction() as session:
            await session.execute(update(OperationTask).where(OperationTask.vm_id == vm_id).values(status="SUCCEEDED"))

        async with db.transaction() as session:
            ft = FaultToleranceCoordinator(session, Admission(session, policy, clock), clock)
            dis = await ft.disable_fault_tolerance(project_id, vm_id, context=OperationContext("op", "r8", "ft-dis"))
            assert dis.replayed is False

        # SecurityAndBondCoordinator happy + conflict + not found + AgentError paths
        agent = SimpleNamespace(
            define_security_group=AsyncMock(),
            define_bond=AsyncMock(
                return_value=HostBondResult(name="bond0", mode="802.3ad", members=["eth0", "eth1"], active=True)
            ),
            delete_bond=AsyncMock(),
        )
        async with db.transaction() as session:
            sb = SecurityAndBondCoordinator(session, Admission(session, policy, clock), agent)
            sg_rules = [SecurityRuleSpec(direction="in", action="accept", protocol="tcp", port_start=22, port_end=22)]
            with pytest.raises(ProjectNotFoundError):
                await sb.create_security_group(uuid4(), body=SecurityGroupCreate(name="sg1", rules=sg_rules))

            sg = await sb.create_security_group(project_id, body=SecurityGroupCreate(name="sg-app", rules=sg_rules))
            with pytest.raises(NetworkingConflictError):
                await sb.create_security_group(project_id, body=SecurityGroupCreate(name="sg-app", rules=sg_rules))

            assert len(await sb.list_security_groups(project_id)) == 1
            await sb.apply_security_group_to_node(project_id, sg.id, n1_id)

            agent.define_security_group = AsyncMock(side_effect=AgentError("nwfilter boom"))
            with pytest.raises(NodeUnavailableError):
                await sb.apply_security_group_to_node(project_id, sg.id, n1_id)
            with pytest.raises(SecurityGroupNotFoundError):
                await sb.apply_security_group_to_node(project_id, uuid4(), n1_id)

            await sb.delete_security_group(project_id, sg.id)
            with pytest.raises(SecurityGroupNotFoundError):
                await sb.delete_security_group(project_id, sg.id)

            bond = await sb.create_bond(
                HostBondCreate(node_id=n1_id, name="bond0", mode="802.3ad", members=["eth0", "eth1"])
            )
            assert len(await sb.list_bonds(node_id=n1_id)) == 1
            with pytest.raises(NetworkingConflictError):
                await sb.create_bond(
                    HostBondCreate(node_id=n1_id, name="bond0", mode="802.3ad", members=["eth0", "eth1"])
                )

            await sb.delete_bond(bond.id)
            with pytest.raises(VirtualNetworkNotFoundError):
                await sb.delete_bond(bond.id)
    finally:
        await db.dispose()
