"""
The VM inventory and event log: reconciliation, queries and retention.
"""

import asyncio
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

from harness import Backend, LocalBackend
from sqlalchemy import func, select

from virtbyte_backend.models import (
    DEFAULT_CLUSTER_ID,
    DEFAULT_PROJECT_ID,
    Cluster,
    DiscoveredVm,
    InfrastructureEvent,
    ManagedVm,
    Node,
)
from virtbyte_backend.workers.collector import Collector, CollectorCallbacks, CollectorOptions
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
A, B, C = (UUID(int=number) for number in (1, 2, 3))


def vm(domain: UUID, name: str, state: str = "running") -> dict[str, object]:
    return {"uuid": str(domain), "name": name, "state": state, "vcpus": 2, "memory_bytes": 1024}


def scan(*vms: dict[str, object]) -> NodeObservation:
    return NodeObservation.model_validate(
        {
            "collected_at_unix_ms": 1,
            "host": HOST,
            "hypervisor": {"driver": "QEMU", "libvirt_version": 1, "hypervisor_version": 1, "vms": list(vms)},
        }
    )


def failed_scan() -> NodeObservation:
    return NodeObservation.model_validate({"collected_at_unix_ms": 1, "host": HOST, "hypervisor_error": "libvirt down"})


async def add_node(local: LocalBackend, name: str = "kvm1", cluster: UUID | None = None) -> UUID:
    node = Node(
        cluster_id=cluster or DEFAULT_CLUSTER_ID,
        name=name,
        endpoint="https://127.0.0.1:8443",
        certificate_sha256=name.encode().ljust(32, b"x"),
    )
    async with local.services.database.transaction() as session:
        session.add(node)
    return node.id


async def add_cluster(local: LocalBackend, name: str) -> UUID:
    cluster = Cluster(name=name)
    async with local.services.database.transaction() as session:
        session.add(cluster)
    return cluster.id


async def events(local: LocalBackend, **query: str) -> list[Json]:
    page: Json = (await local.browser.get("/api/v1/events", params=query)).json()
    items: list[Json] = page["items"]
    return items


async def vms(local: LocalBackend, **query: str) -> list[Json]:
    page: Json = (await local.browser.get("/api/v1/vms", params=query)).json()
    items: list[Json] = page["items"]
    return items


async def test_a_first_scan_stores_the_vms_and_records_their_discovery(local: LocalBackend) -> None:
    node = await add_node(local)

    await local.services.nodes.record_observation(node, scan(vm(A, "web"), vm(B, "db")))

    assert {item["name"] for item in await vms(local)} == {"web", "db"}
    recorded = await events(local)
    assert {item["kind"] for item in recorded} == {"vm.discovered"}
    assert {item["details"]["name"] for item in recorded} == {"web", "db"}


async def test_an_unchanged_scan_records_nothing_new(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_observation(node, scan(vm(A, "web")))

    await local.services.nodes.record_observation(node, scan(vm(A, "web")))

    assert len(await events(local)) == 1
    assert len(await vms(local)) == 1


async def test_a_power_state_change_is_recorded_once(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_observation(node, scan(vm(A, "web")))
    before = (await vms(local))[0]

    local.clock.advance(timedelta(seconds=5))
    await local.services.nodes.record_observation(node, scan(vm(A, "web", "stopped")))
    await local.services.nodes.record_observation(node, scan(vm(A, "web", "stopped")))
    after = (await vms(local))[0]

    changes = await events(local, kind="vm.state_changed")
    assert [(c["details"]["previous"], c["details"]["current"]) for c in changes] == [("running", "stopped")]
    assert after["id"] == before["id"]
    assert after["state"] == "stopped"
    assert after["state_changed_at_unix_ms"] > before["state_changed_at_unix_ms"]
    assert after["first_seen_at_unix_ms"] == before["first_seen_at_unix_ms"]


async def test_a_vm_missing_from_a_complete_scan_is_removed_and_remembered(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_observation(node, scan(vm(A, "web"), vm(B, "db")))

    await local.services.nodes.record_observation(node, scan(vm(B, "db")))

    assert [item["name"] for item in await vms(local)] == ["db"]
    removed = await events(local, kind="vm.removed")
    assert [item["details"]["name"] for item in removed] == ["web"]
    assert removed[0]["domain_uuid"] == str(A)


async def test_an_empty_complete_scan_removes_every_vm(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_observation(node, scan(vm(A, "web")))

    await local.services.nodes.record_observation(node, scan())

    assert await vms(local) == []


async def test_a_failed_scan_never_removes_vms_or_records_events(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_observation(node, scan(vm(A, "web")))

    await local.services.nodes.record_observation(node, failed_scan())

    assert [item["name"] for item in await vms(local)] == ["web"]
    assert len(await events(local)) == 1


async def test_a_domain_listed_twice_is_stored_once(local: LocalBackend) -> None:
    node = await add_node(local)

    await local.services.nodes.record_observation(node, scan(vm(A, "old"), vm(A, "new")))

    assert [item["name"] for item in await vms(local)] == ["new"]


async def test_the_same_domain_uuid_may_exist_on_two_nodes(local: LocalBackend) -> None:
    first, second = await add_node(local, "a"), await add_node(local, "b")

    await local.services.nodes.record_observation(first, scan(vm(A, "web")))
    await local.services.nodes.record_observation(second, scan(vm(A, "web")))

    assert {item["node_name"] for item in await vms(local)} == {"a", "b"}


async def test_losing_and_regaining_contact_is_recorded_once_each(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_failure(node, "never reached")
    await local.services.nodes.record_observation(node, scan())

    await local.services.nodes.record_failure(node, "timeout")
    await local.services.nodes.record_failure(node, "timeout again")
    await local.services.nodes.record_observation(node, scan())

    kinds = [item["kind"] for item in reversed(await events(local))]
    assert kinds == ["node.connection_lost", "node.connection_restored"]


async def test_vms_filter_across_clusters_by_node_state_and_name(local: LocalBackend) -> None:
    lab = await add_cluster(local, "Lab")
    first, second = await add_node(local, "a"), await add_node(local, "b", lab)
    await local.services.nodes.record_observation(first, scan(vm(A, "Web-1"), vm(B, "db", "stopped")))
    await local.services.nodes.record_observation(second, scan(vm(C, "web_2"), vm(uuid4(), "100%")))

    by_cluster = await vms(local, cluster_id=str(lab))
    by_node = await vms(local, node_id=str(first))
    by_state = await vms(local, state="stopped")
    by_name = await vms(local, q="WEB")
    by_wildcard = await vms(local, q="%")
    by_underscore = await vms(local, q="w_b")

    assert {item["name"] for item in by_cluster} == {"web_2", "100%"}
    assert {item["name"] for item in by_node} == {"Web-1", "db"}
    assert [item["name"] for item in by_state] == ["db"]
    assert {item["name"] for item in by_name} == {"Web-1", "web_2"}
    assert [item["name"] for item in by_wildcard] == ["100%"]
    assert by_underscore == []
    assert {item["cluster_name"] for item in by_cluster} == {"Lab"}


async def test_vms_page_with_a_cursor(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_observation(node, scan(*(vm(UUID(int=10 + n), f"vm{n}") for n in range(5))))

    first = (await local.browser.get("/api/v1/vms", params={"limit": 2})).json()
    second = (await local.browser.get("/api/v1/vms", params={"limit": 2, "after": first["next_after"]})).json()
    last = (await local.browser.get("/api/v1/vms", params={"limit": 2, "after": second["next_after"]})).json()

    names = [item["name"] for page in (first, second, last) for item in page["items"]]
    assert len(names) == len(set(names)) == 5
    assert last["next_after"] is None


async def test_vms_are_stale_when_their_node_stops_answering(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_observation(node, scan(vm(A, "web")))
    fresh = (await vms(local))[0]["stale"]

    await local.services.nodes.record_failure(node, "timeout")
    failing = (await vms(local))[0]["stale"]

    assert (fresh, failing) == (False, True)


async def test_one_vm_is_fetched_by_id_and_an_unknown_one_is_not_found(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_observation(node, scan(vm(A, "web")))
    listed = (await vms(local))[0]

    found = await local.browser.get(f"/api/v1/vms/{listed['id']}")
    missing = await local.browser.get(f"/api/v1/vms/{uuid4()}")
    invalid = await local.browser.get("/api/v1/vms", params={"state": "melted"})

    assert found.json() == listed
    assert missing.status_code == 404
    assert invalid.status_code == 422


async def test_events_come_newest_first_filter_and_page(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_observation(node, scan(vm(A, "web")))
    await local.services.nodes.record_observation(node, scan(vm(A, "web", "paused")))
    await local.services.nodes.record_observation(node, scan())

    everything = await events(local)
    first = (await local.browser.get("/api/v1/events", params={"limit": 2})).json()
    rest = (await local.browser.get("/api/v1/events", params={"limit": 2, "before": first["next_before"]})).json()
    only_node = await events(local, node_id=str(node))
    nobody = await events(local, node_id=str(uuid4()))
    unknown_kind = await local.browser.get("/api/v1/events", params={"kind": "x"})

    assert [item["kind"] for item in everything] == ["vm.removed", "vm.state_changed", "vm.discovered"]
    assert [item["kind"] for item in rest["items"]] == ["vm.discovered"]
    assert rest["next_before"] is None
    exact = (await local.browser.get("/api/v1/events", params={"limit": 3})).json()
    assert exact["items"] == everything
    assert exact["next_before"] is None
    assert len(only_node) == 3
    assert nobody == []
    assert unknown_kind.status_code == 422


async def test_old_events_are_pruned_and_recent_ones_kept(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_observation(node, scan(vm(A, "web")))
    local.clock.advance(timedelta(days=20))
    await local.services.nodes.record_observation(node, scan())

    local.clock.advance(timedelta(days=15))
    deleted = await local.services.inventory.prune_events(timedelta(days=30))

    assert deleted == 1
    assert [item["kind"] for item in await events(local)] == ["vm.removed"]


async def test_the_collector_prunes_after_a_round(local: LocalBackend) -> None:
    calls: list[int] = []

    async def housekeeping() -> None:
        calls.append(1)

    state = local.app.state
    collector = Collector(
        state.database,
        None,  # type: ignore[arg-type]
        CollectorOptions(state.policy, state.clock, interval=0.01, concurrency=1),
        CollectorCallbacks(housekeeping=housekeeping),
    )
    collector.start()
    await asyncio.sleep(0.1)
    await collector.stop()

    assert calls


async def test_concurrent_scans_of_one_node_leave_one_row_per_domain(local: LocalBackend) -> None:
    node = await add_node(local)

    await asyncio.gather(*(local.services.nodes.record_observation(node, scan(vm(A, "web"))) for _ in range(6)))

    async with local.services.database.transaction() as session:
        rows = await session.scalar(select(func.count()).select_from(DiscoveredVm))
        discovered = await session.scalar(select(func.count()).select_from(InfrastructureEvent))
    assert (rows, discovered) == (1, 1)


async def test_inventory_requires_a_platform_admin(backend: Backend) -> None:
    async with backend.browser() as browser:
        anonymous = await browser.get("/api/v1/vms")
        await backend.sign_in(browser, subject="bob", name="Bob")
        member = await browser.get("/api/v1/events")

    assert anonymous.status_code == 401
    assert member.status_code == 403


async def test_managed_project_vms_are_excluded_from_discovered_inventory(local: LocalBackend) -> None:
    node = await add_node(local)
    managed_uuid, unmanaged_uuid, deleted_uuid = uuid4(), uuid4(), uuid4()
    await local.services.nodes.record_observation(
        node,
        scan(vm(managed_uuid, "project-vm"), vm(unmanaged_uuid, "host-only"), vm(deleted_uuid, "orphan-deleted")),
    )
    listed_before = {item["name"]: item["id"] for item in await vms(local)}
    assert set(listed_before) == {"project-vm", "host-only", "orphan-deleted"}

    async with local.services.database.transaction() as session:
        session.add(
            ManagedVm(
                project_id=DEFAULT_PROJECT_ID,
                node_id=node,
                libvirt_uuid=managed_uuid,
                name="project-vm",
                vcpus=2,
                memory_bytes=1024,
            )
        )
        session.add(
            ManagedVm(
                project_id=DEFAULT_PROJECT_ID,
                node_id=node,
                libvirt_uuid=deleted_uuid,
                name="orphan-deleted",
                vcpus=2,
                memory_bytes=1024,
                deleted_at=local.clock(),
            )
        )

    listed_after = await vms(local)
    assert {item["name"] for item in listed_after} == {"host-only", "orphan-deleted"}
    hidden = await local.browser.get(f"/api/v1/vms/{listed_before['project-vm']}")
    assert hidden.status_code == 404
