"""
Storage pools reported by nodes: reconciliation and the API.
"""

from typing import Any
from uuid import UUID, uuid4

from harness import ORIGIN, Backend, LocalBackend
from node_support import add_node

from virtbyte_backend.domain.identity_inputs import MembershipAssignment
from virtbyte_backend.domain.role_defaults import ROLE_OPERATOR_ID
from virtbyte_backend.models import DEFAULT_CLUSTER_ID, DEFAULT_PROJECT_ID, Node
from virtbyte_contracts.agent import CAPABILITY_PROVISIONING
from virtbyte_contracts.observation import NodeObservation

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


def pool(identity: int, name: str, kind: str = "dir", used: int = 400) -> Json:
    return {
        "uuid": str(UUID(int=identity)),
        "name": name,
        "type": kind,
        "state": "running",
        "capacity_bytes": 1000,
        "allocation_bytes": used,
        "available_bytes": 1000 - used,
        "target_path": f"/pools/{name}",
    }


def scan(*pools: Json, storage_error: str | None = None) -> NodeObservation:
    return NodeObservation.model_validate(
        {
            "collected_at_unix_ms": 1,
            "host": HOST,
            "hypervisor": {
                "driver": "QEMU",
                "libvirt_version": 1,
                "hypervisor_version": 1,
                "vms": [],
                "storage_pools": list(pools),
                "storage_error": storage_error,
            },
        }
    )


async def pools(local: LocalBackend, **query: str) -> list[Json]:
    page: Json = (await local.browser.get("/api/v1/storage/pools", params=query)).json()
    items: list[Json] = page["items"]
    return items


async def test_pools_are_stored_updated_and_removed_with_each_complete_scan(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_observation(node, scan(pool(1, "images"), pool(2, "fast", "logical")))
    first = {item["name"]: item for item in await pools(local)}

    await local.services.nodes.record_observation(node, scan(pool(1, "images", used=900)))
    second = await pools(local)

    assert set(first) == {"images", "fast"}
    assert first["images"]["available_bytes"] == 600
    assert [item["name"] for item in second] == ["images"]
    assert second[0]["available_bytes"] == 100
    assert second[0]["id"] == first["images"]["id"]


async def test_a_failed_pool_query_keeps_the_last_pools(local: LocalBackend) -> None:
    node = await add_node(local)
    await local.services.nodes.record_observation(node, scan(pool(1, "images")))

    await local.services.nodes.record_observation(node, scan(storage_error="storage collection failed"))

    assert [item["name"] for item in await pools(local)] == ["images"]


async def test_pools_filter_by_node_and_type_and_mark_stale_nodes(local: LocalBackend) -> None:
    first, second = await add_node(local, "a"), await add_node(local, "b")
    await local.services.nodes.record_observation(first, scan(pool(1, "images"), pool(2, "vg", "logical")))
    await local.services.nodes.record_observation(second, scan(pool(3, "images")))

    by_node = await pools(local, node_id=str(second))
    by_type = await pools(local, type="logical")
    await local.services.nodes.record_failure(first, "timeout")
    stale = {item["node_name"]: item["stale"] for item in await pools(local)}

    assert [item["node_name"] for item in by_node] == ["b"]
    assert [item["name"] for item in by_type] == ["vg"]
    assert stale == {"a": True, "b": False}


async def test_the_same_pool_uuid_on_two_nodes_is_two_pools(local: LocalBackend) -> None:
    first, second = await add_node(local, "a"), await add_node(local, "b")

    await local.services.nodes.record_observation(first, scan(pool(1, "shared")))
    await local.services.nodes.record_observation(second, scan(pool(1, "shared")))

    assert len(await pools(local)) == 2


async def test_pools_need_a_platform_admin(backend: Backend) -> None:
    async with backend.browser() as browser:
        anonymous = await browser.get("/api/v1/storage/pools")
        await backend.sign_in(browser, subject="bob", name="Bob")
        member = await browser.get("/api/v1/storage/pools")

    assert (anonymous.status_code, member.status_code) == (401, 403)


async def test_unused_ids_are_not_pools(local: LocalBackend) -> None:
    assert await pools(local, node_id=str(uuid4())) == []


async def test_networks_are_listed_and_follow_each_scan(local: LocalBackend) -> None:
    node = await add_node(local)
    network = {"uuid": str(UUID(int=7)), "name": "lan", "active": True, "bridge": "br0"}
    observation = scan(pool(1, "images")).model_dump(mode="json")
    observation["hypervisor"]["networks"] = [network]

    await local.services.nodes.record_observation(node, NodeObservation.model_validate(observation))
    listed = (await local.browser.get("/api/v1/networks")).json()["items"]
    observation["hypervisor"]["networks"] = []
    await local.services.nodes.record_observation(node, NodeObservation.model_validate(observation))
    gone = (await local.browser.get("/api/v1/networks")).json()["items"]

    assert [(n["name"], n["active"], n["bridge"]) for n in listed] == [("lan", True, "br0")]
    assert gone == []


async def test_project_members_with_provision_or_storage_permissions_can_list_pools_and_provision(
    backend: Backend,
) -> None:
    """
    Verify non-admin members with provisioning/storage grants can list pools & networks and provision a VM.

    :param backend: OIDC-authenticated backend test harness.
    """
    node = Node(
        cluster_id=DEFAULT_CLUSTER_ID,
        name="kvm-member-test",
        endpoint="https://127.0.0.1:8443",
        certificate_sha256=b"m" * 32,
    )
    async with backend.services.database.transaction() as session:
        session.add(node)

    observation = scan(pool(10, "images")).model_dump(mode="json")
    observation["capabilities"] = [CAPABILITY_PROVISIONING]
    observation["host"]["kvm_present"] = True
    observation["host"]["kvm_accessible"] = True
    observation["host"]["memory_total_bytes"] = 32 << 30
    observation["host"]["memory_available_bytes"] = 16 << 30
    observation["hypervisor"]["kvm_supported"] = True
    observation["hypervisor"]["storage_pools"][0]["capacity_bytes"] = 200 << 30
    observation["hypervisor"]["storage_pools"][0]["available_bytes"] = 150 << 30
    observation["hypervisor"]["networks"] = [{"uuid": str(UUID(int=17)), "name": "default", "active": True}]
    await backend.services.nodes.record_observation(node.id, NodeObservation.model_validate(observation))

    async with backend.browser() as browser:
        await backend.sign_in(browser, subject="alice-ops", name="Alice Ops")
        user = next(u for u in await backend.services.identity.list_users() if u.subject == "alice-ops")
        await backend.services.identity.set_member(
            user.id, DEFAULT_PROJECT_ID, MembershipAssignment(ROLE_OPERATOR_ID), actor="t"
        )

        pools_res = await browser.get("/api/v1/storage/pools")
        nets_res = await browser.get("/api/v1/networks")
        assert pools_res.status_code == 200
        assert nets_res.status_code == 200
        pool_id = pools_res.json()["items"][0]["id"]
        net_id = nets_res.json()["items"][0]["id"]

        csrf = (await browser.get("/auth/session")).json()["csrf_token"]
        prov = await browser.post(
            f"/api/v1/projects/{DEFAULT_PROJECT_ID}/provision",
            json={
                "name": "member-vm-01",
                "vcpus": 1,
                "memory_mib": 512,
                "disk_gib": 10,
                "storage_pool_id": pool_id,
                "network_id": net_id,
            },
            headers={"x-csrf-token": csrf, "origin": ORIGIN, "Idempotency-Key": "member-prov-1"},
        )
        assert prov.status_code == 202, prov.text


async def test_a_pool_with_a_reserved_disk_is_kept_when_it_disappears(local: LocalBackend) -> None:
    from sqlalchemy import select

    from virtbyte_backend.models import ManagedVm, StoragePool, VirtualDisk

    node = await add_node(local)
    await local.services.nodes.record_observation(node, scan(pool(1, "images")))
    async with local.services.database.transaction() as session:
        stored = (await session.scalars(select(StoragePool))).one()
        vm = ManagedVm(
            project_id=UUID("01900000-0000-7000-8000-000000000002"),
            node_id=node,
            libvirt_uuid=uuid4(),
            name="x",
            vcpus=1,
            memory_bytes=1,
        )
        session.add(vm)
        await session.flush()
        session.add(
            VirtualDisk(project_id=vm.project_id, vm_id=vm.id, pool_id=stored.id, volume_name="v", capacity_bytes=1)
        )

    await local.services.nodes.record_observation(node, scan())

    kept = await pools(local)
    assert [(item["name"], item["state"]) for item in kept] == [("images", "inactive")]
