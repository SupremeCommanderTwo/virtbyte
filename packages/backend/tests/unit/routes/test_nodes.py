"""
Nodes over HTTP: listing, details, freshness and maintenance intent.
"""

import asyncio
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from harness import LocalBackend
from node_support import add_node
from sqlalchemy import select

from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.models import DEFAULT_CLUSTER_ID, ManagementAudit
from virtbyte_contracts.observation import NodeObservation

# Decoded JSON from the API: its shape is checked by the assertions themselves.
type Json = dict[str, Any]

HOST = {
    "hostname": "kvm1",
    "os": "Linux",
    "kernel": "6",
    "architecture": "x86_64",
    "cpu_model": "cpu",
    "logical_cpus": 8,
    "memory_total_bytes": 100,
    "memory_available_bytes": 50,
    "uptime_seconds": 1,
    "kvm_present": True,
    "kvm_accessible": True,
    "filesystems": [],
    "interfaces": [],
}
VM = {
    "uuid": "6f5b1d76-0a7e-4a3c-9d38-1a6a3e9d2a11",
    "name": "vm1",
    "state": "running",
    "vcpus": 2,
    "memory_bytes": 1024,
}
HYPERVISOR = {"driver": "QEMU", "libvirt_version": 1, "hypervisor_version": 1, "vms": [VM]}


def observation(**changes: object) -> NodeObservation:
    return NodeObservation.model_validate(
        {"collected_at_unix_ms": 1_700_000_000_000, "host": HOST, "hypervisor": HYPERVISOR} | changes
    )


async def get(local: LocalBackend, node: UUID) -> Json:
    response = await local.browser.get(f"/api/v1/nodes/{node}")
    body: Json = response.json()
    return body


async def test_a_node_that_never_reported_is_joining(local: LocalBackend) -> None:
    node = await add_node(local)

    detail = await get(local, node)

    assert detail["summary"]["status"] == "joining"
    assert detail["host"] is None
    assert detail["host_stale"] is True


async def test_a_reporting_node_is_online_and_summarized(local: LocalBackend) -> None:
    node = await add_node(local)

    await local.services.nodes.record_observation(node, observation())
    summary = (await get(local, node))["summary"]

    assert summary["status"] == "online"
    assert (summary["hostname"], summary["logical_cpus"], summary["vm_count"]) == ("kvm1", 8, 1)
    assert summary["cluster_name"] == "Default"


async def test_silence_makes_a_node_suspect_then_offline_but_keeps_its_data(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_observation(node, observation())

    local.clock.advance(timedelta(seconds=31))
    suspect = await get(local, node)
    local.clock.advance(timedelta(seconds=30))
    offline = await get(local, node)

    assert suspect["summary"]["status"] == "suspect"
    assert offline["summary"]["status"] == "offline"
    assert offline["host"]["hostname"] == "kvm1"
    assert offline["host_stale"] is True


async def test_a_failing_collector_degrades_the_node_and_marks_only_its_data_stale(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_observation(node, observation())

    await local.services.nodes.record_observation(
        node, observation(hypervisor=None, hypervisor_error="libvirt is down")
    )
    detail = await get(local, node)

    assert detail["summary"]["status"] == "degraded"
    assert detail["hypervisor_error"] == "libvirt is down"
    assert detail["hypervisor_stale"] is True
    assert detail["hypervisor"]["driver"] == "QEMU"
    assert detail["host_stale"] is False


async def test_a_failed_poll_keeps_the_last_observation(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_observation(node, observation())

    await local.services.nodes.record_failure(node, "agent request failed")
    detail = await get(local, node)

    assert detail["connection_error"] == "agent request failed"
    assert detail["host"]["hostname"] == "kvm1"
    assert detail["summary"]["status"] == "degraded"


async def test_a_good_poll_clears_the_connection_error(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_failure(node, "boom")

    await local.services.nodes.record_observation(node, observation())

    assert (await get(local, node))["connection_error"] is None


async def test_nodes_filter_by_cluster_and_page(local: LocalBackend) -> None:
    other = (await local.post("/api/v1/clusters", {"name": "Other"})).json()["id"]
    for name in ("a", "b", "c"):
        await add_node(local, name)

    in_default = (await local.browser.get(f"/api/v1/nodes?cluster_id={DEFAULT_CLUSTER_ID}&limit=2")).json()
    in_other = (await local.browser.get(f"/api/v1/nodes?cluster_id={other}")).json()

    assert len(in_default["items"]) == 2
    assert in_default["next_after"] is not None
    assert in_other["items"] == []
    assert in_other["next_after"] is None

    exact = (await local.browser.get(f"/api/v1/nodes?cluster_id={DEFAULT_CLUSTER_ID}&limit=3")).json()
    assert len(exact["items"]) == 3
    assert exact["next_after"] is None


async def test_node_page_parameters_are_validated(local: LocalBackend) -> None:
    for params in ({"limit": 0}, {"limit": 101}, {"after": "invalid"}):
        response = await local.browser.get("/api/v1/nodes", params=params)
        assert response.status_code == 422


async def test_an_unknown_node_is_not_found(local: LocalBackend) -> None:
    response = await local.browser.get("/api/v1/nodes/01900000-0000-7000-8000-0000000000aa")

    assert response.status_code == 404


async def maintenance(local: LocalBackend, node: UUID, **body: object) -> tuple[int, Json]:
    response = await local.post(f"/api/v1/nodes/{node}/maintenance", body)
    return response.status_code, response.json()


async def test_maintenance_is_entered_and_left_with_a_version_check(local: LocalBackend) -> None:
    node = await add_node(local)

    entered, body = await maintenance(local, node, enabled=True, reason="  Replace drive  ", expected_version=0)
    left, after = await maintenance(local, node, enabled=False, expected_version=1)

    assert entered == 200
    assert body["summary"]["maintenance"] is True
    assert body["summary"]["maintenance_reason"] == "Replace drive"
    assert body["summary"]["configuration_version"] == 1
    assert left == 200
    assert after["summary"]["maintenance"] is False
    assert after["summary"]["maintenance_reason"] is None
    assert after["summary"]["configuration_version"] == 2


async def test_a_stale_version_is_a_conflict(local: LocalBackend) -> None:
    node = await add_node(local)
    await maintenance(local, node, enabled=True, reason="x", expected_version=0)

    status, _ = await maintenance(local, node, enabled=False, expected_version=0)

    assert status == 409


async def test_concurrent_changes_with_one_version_let_exactly_one_win(local: LocalBackend) -> None:
    node = await add_node(local)

    results = await asyncio.gather(
        *(maintenance(local, node, enabled=True, reason=f"r{n}", expected_version=0) for n in range(6))
    )

    assert sorted(status for status, _ in results) == [200, 409, 409, 409, 409, 409]
    assert (await get(local, node))["summary"]["configuration_version"] == 1


@pytest.mark.parametrize(
    "body",
    [
        {"enabled": True, "reason": None, "expected_version": 0},
        {"enabled": True, "reason": "   ", "expected_version": 0},
        {"enabled": True, "reason": "bad\x07reason", "expected_version": 0},
        {"enabled": True, "reason": "x" * 513, "expected_version": 0},
        {"enabled": False, "reason": "why", "expected_version": 0},
    ],
)
async def test_invalid_reasons_are_rejected(local: LocalBackend, body: dict[str, object]) -> None:
    node = await add_node(local)

    status, _ = await maintenance(local, node, **body)

    assert status == 422
    assert (await get(local, node))["summary"]["configuration_version"] == 0


async def test_a_revoked_node_rejects_configuration_changes(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.revoke(node, audit=AuditContext("t", "r"))

    status, _ = await maintenance(local, node, enabled=True, reason="x", expected_version=0)

    assert status == 409
    assert (await get(local, node))["summary"]["status"] == "revoked"


async def test_maintenance_needs_csrf_and_is_audited_with_the_actor(local: LocalBackend) -> None:
    node = await add_node(local)
    refused = await local.browser.post(
        f"/api/v1/nodes/{node}/maintenance", json={"enabled": True, "reason": "x", "expected_version": 0}
    )
    await maintenance(local, node, enabled=True, reason="Drive", expected_version=0)

    async with local.services.database.transaction() as session:
        [event] = (await session.scalars(select(ManagementAudit))).all()
    assert refused.status_code == 403
    assert event.action == "node.maintenance.enter"
    assert event.actor == "local-operator"
    assert event.details == {"reason": "Drive", "version": 1}


async def test_observations_do_not_change_maintenance_intent(local: LocalBackend) -> None:
    node = await add_node(local)
    await maintenance(local, node, enabled=True, reason="Drive", expected_version=0)

    await local.services.nodes.record_observation(node, observation())

    summary = (await get(local, node))["summary"]
    assert summary["maintenance"] is True
    assert summary["configuration_version"] == 1
