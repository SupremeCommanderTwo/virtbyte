"""
Automatic placement among explicit candidate pairs.
"""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from harness import LocalBackend
from image_support import needs_sandbox
from provision_support import BASE, GIB, Cloud, Json, Site, build_cloud, key, request_body
from sqlalchemy import select

from virtbyte_backend.models import ManagedVm, Node

pytestmark = needs_sandbox


@pytest.fixture
async def trio(imaged: LocalBackend, tmp_path: Path) -> AsyncIterator[Cloud]:
    cloud = await build_cloud(imaged, tmp_path, sites=3, memory=16 * GIB)
    yield cloud
    cloud.close()


def pairs(*sites: Site) -> list[Json]:
    return [{"storage_pool_id": str(s.pool_id), "network_id": str(s.network_id)} for s in sites]


def schedule_body(sites: list[Site], **changes: object) -> Json:
    base = request_body(sites[0])
    base.pop("storage_pool_id")
    base.pop("network_id")
    return {**base, "candidates": pairs(*sites), **changes}


async def placed_on(cloud: Cloud, response: Any) -> str:
    vm = (await cloud.local.browser.get(f"{BASE}/vms/{response.json()['vm_id']}")).json()
    return str(vm["node_name"])


async def fill(site: Site, memory: int) -> None:
    from uuid import uuid4 as fresh

    await site.report(
        vms=[
            {"uuid": str(fresh()), "name": f"load-{site.name}", "state": "running", "vcpus": 1, "memory_bytes": memory}
        ]
    )


async def test_the_candidate_with_the_most_memory_left_wins(trio: Cloud) -> None:
    a, b, c = trio.sites
    await fill(a, 10 * GIB)
    await fill(b, 2 * GIB)
    await fill(c, 6 * GIB)

    response = await trio.local.post(f"{BASE}/schedule", schedule_body(trio.sites), key())

    assert response.status_code == 202
    assert await placed_on(trio, response) == "kvm2"


async def test_ties_break_by_ascending_ids_whatever_the_request_order(trio: Cloud) -> None:
    ordered = sorted(trio.sites, key=lambda s: str(s.node_id))
    first = await trio.local.post(f"{BASE}/schedule", schedule_body(list(reversed(trio.sites)), name="a"), key())

    assert await placed_on(trio, first) == ordered[0].name


async def test_unacceptable_candidates_are_skipped(trio: Cloud) -> None:
    a, b, c = trio.sites
    await a.report(kvm=False)
    await c.report(capabilities=["vm-actions-v1"])

    response = await trio.local.post(f"{BASE}/schedule", schedule_body(trio.sites), key())

    assert await placed_on(trio, response) == b.name


async def test_when_nothing_is_acceptable_nothing_is_created_and_reasons_are_given(trio: Cloud) -> None:
    for site in trio.sites:
        await site.report(kvm=False)

    response = await trio.local.post(f"{BASE}/schedule", schedule_body(trio.sites), key())

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert "no acceptable candidate" in detail and "KVM" in detail
    async with trio.local.services.database.transaction() as session:
        assert (await session.scalars(select(ManagedVm))).first() is None


async def test_a_retry_with_permuted_and_duplicated_pairs_returns_the_same_task(trio: Cloud) -> None:
    headers = key()
    a, b, c = trio.sites
    first = await trio.local.post(f"{BASE}/schedule", schedule_body([a, b, c]), headers)
    await fill(b, 0)
    await a.report(kvm=False)
    again = await trio.local.post(f"{BASE}/schedule", schedule_body([c, a, b, a, c]), headers)

    assert first.json()["task_id"] == again.json()["task_id"]
    assert again.json()["replayed"] is True


async def test_a_key_reused_for_other_intent_conflicts_but_scopes_are_separate(trio: Cloud) -> None:
    headers = key()
    a, b, _ = trio.sites
    await trio.local.post(f"{BASE}/schedule", schedule_body([a, b]), headers)

    other_intent = await trio.local.post(f"{BASE}/schedule", schedule_body([a, b], vcpus=3), headers)
    pinned = await trio.local.post(f"{BASE}/provision", request_body(a, name="pinned"), headers)

    assert other_intent.status_code == 409
    assert pinned.status_code == 202


async def test_the_number_of_candidates_is_bounded(trio: Cloud) -> None:
    too_many = [{"storage_pool_id": str(uuid4()), "network_id": str(uuid4())} for _ in range(17)]

    empty = await trio.local.post(f"{BASE}/schedule", {**schedule_body(trio.sites), "candidates": []}, key())
    many = await trio.local.post(f"{BASE}/schedule", {**schedule_body(trio.sites), "candidates": too_many}, key())

    assert empty.status_code == many.status_code == 422


async def test_an_unknown_candidate_is_rejected_whole(trio: Cloud) -> None:
    bad = [*pairs(*trio.sites), {"storage_pool_id": str(uuid4()), "network_id": str(uuid4())}]

    response = await trio.local.post(f"{BASE}/schedule", {**schedule_body(trio.sites), "candidates": bad}, key())

    assert response.status_code == 422


async def test_concurrent_scheduling_never_overbooks_any_node(trio: Cloud) -> None:
    responses = await asyncio.gather(
        *(
            trio.local.post(
                f"{BASE}/schedule", schedule_body(trio.sites, name=f"vm{n}", vcpus=4, memory_mib=7 * 1024), key()
            )
            for n in range(10)
        )
    )

    accepted = [r for r in responses if r.status_code == 202]
    assert len(accepted) == 6
    per_node: dict[str, int] = {}
    for response in accepted:
        node = await placed_on(trio, response)
        per_node[node] = per_node.get(node, 0) + 1
    assert sorted(per_node.values()) == [2, 2, 2]
    async with trio.local.services.database.transaction() as session:
        nodes = (await session.scalars(select(Node))).all()
    assert len(nodes) == 3
