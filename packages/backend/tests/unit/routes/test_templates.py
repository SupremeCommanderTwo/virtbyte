"""
Templates: immutable defaults bound to READY images.
"""

import asyncio
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from harness import LocalBackend
from image_support import BASE, MIB, Json, needs_sandbox, qcow2_image, raw_image, ready_image, reserve
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from virtbyte_backend.models import VmTemplate

pytestmark = needs_sandbox

BODY = {"vcpus": 2, "memory_mib": 1024, "disk_gib": 10}


def body(image: Json, **changes: object) -> Json:
    return {"name": "small", "image_version_id": image["id"], **BODY, **changes}


async def test_a_template_binds_a_ready_image_to_sizing_defaults(imaged: LocalBackend) -> None:
    image = await ready_image(imaged, raw_image())

    response = await imaged.post(f"{BASE}/templates", body(image))

    template = response.json()
    assert response.status_code == 201
    assert (template["vcpus"], template["memory_mib"], template["disk_gib"]) == (2, 1024, 10)
    fetched = (await imaged.browser.get(f"{BASE}/templates/{template['id']}")).json()
    assert fetched == template


async def test_an_image_that_is_not_ready_or_not_ours_is_refused(imaged: LocalBackend) -> None:
    pending = await reserve(imaged, raw_image())
    other = (await imaged.post("/api/v1/projects", {"name": "Other"})).json()["id"]
    ready = await ready_image(imaged, raw_image())

    not_ready = await imaged.post(f"{BASE}/templates", body(pending))
    unknown = await imaged.post(f"{BASE}/templates", body(ready, image_version_id=str(uuid4())))
    foreign = await imaged.post(f"/api/v1/projects/{other}/templates", body(ready))

    assert not_ready.status_code == unknown.status_code == foreign.status_code == 422


async def test_the_disk_must_hold_the_image(imaged: LocalBackend, tmp_path: Path) -> None:
    big = await ready_image(imaged, qcow2_image(tmp_path, size="2G"))

    small = await imaged.post(f"{BASE}/templates", body(big, disk_gib=1))
    fits = await imaged.post(f"{BASE}/templates", body(big, disk_gib=2))

    assert (small.status_code, fits.status_code) == (422, 201)


@pytest.mark.parametrize(
    "bad",
    [
        {"vcpus": 0},
        {"vcpus": 257},
        {"memory_mib": 63},
        {"disk_gib": 0},
        {"disk_gib": 1025},
        {"name": ""},
        {"hardware": {"nic": "e1000"}},
    ],
)
async def test_out_of_range_defaults_are_rejected(imaged: LocalBackend, bad: Json) -> None:
    image = await ready_image(imaged, raw_image(MIB))

    response = await imaged.post(f"{BASE}/templates", body(image, **bad))

    assert response.status_code == 422


async def test_an_idempotency_key_replays_and_conflicts_on_other_defaults(imaged: LocalBackend) -> None:
    image = await ready_image(imaged, raw_image())
    headers = {"Idempotency-Key": "draft-1"}

    first = await imaged.post(f"{BASE}/templates", body(image), headers)
    again = await imaged.post(f"{BASE}/templates", body(image), headers)
    changed = await imaged.post(f"{BASE}/templates", body(image, vcpus=4), headers)
    listed = (await imaged.browser.get(f"{BASE}/templates")).json()["items"]

    assert first.json()["id"] == again.json()["id"]
    assert changed.status_code == 409
    assert len(listed) == 1


async def test_concurrent_requests_with_one_key_create_one_template(imaged: LocalBackend) -> None:
    image = await ready_image(imaged, raw_image())
    headers = {"Idempotency-Key": "same"}

    responses = await asyncio.gather(*(imaged.post(f"{BASE}/templates", body(image), headers) for _ in range(5)))

    assert {response.json()["id"] for response in responses} != set()
    assert len({response.json()["id"] for response in responses}) == 1


async def test_templates_are_immutable_in_the_database(imaged: LocalBackend) -> None:
    image = await ready_image(imaged, raw_image())
    template = (await imaged.post(f"{BASE}/templates", body(image))).json()

    with pytest.raises(DBAPIError, match="immutable"):
        async with imaged.services.database.transaction() as session:
            await session.execute(
                text("UPDATE vm_templates SET vcpus = 4 WHERE id = :id"), {"id": UUID(template["id"])}
            )
    async with imaged.services.database.transaction() as session:
        stored = await session.get(VmTemplate, UUID(template["id"]))
    assert stored is not None and stored.vcpus == 2


async def test_a_project_holds_at_most_128_templates(imaged: LocalBackend) -> None:
    image = await ready_image(imaged, raw_image())
    for number in range(128):
        response = await imaged.post(f"{BASE}/templates", body(image, name=f"t{number}"))
        assert response.status_code == 201

    over = await imaged.post(f"{BASE}/templates", body(image, name="one more"))

    assert over.status_code == 409


async def test_search_is_literal_and_includes_the_image_id_and_paging_is_stable(imaged: LocalBackend) -> None:
    first = await ready_image(imaged, raw_image(), name="a")
    second = await ready_image(imaged, raw_image(), name="b")
    names = ["web 100%", "web_db", "other"]
    for name, image in zip(names, (first, first, second), strict=True):
        await imaged.post(f"{BASE}/templates", body(image, name=name))

    async def found(**query: object) -> list[str]:
        page = (await imaged.browser.get(f"{BASE}/templates", params=query)).json()  # type: ignore[arg-type]
        return [item["name"] for item in page["items"]]

    assert await found(search="%") == ["web 100%"]
    assert await found(search="_") == ["web_db"]
    assert await found(search=second["id"]) == ["other"]
    pages = (await imaged.browser.get(f"{BASE}/templates", params={"limit": 2})).json()
    rest = (await imaged.browser.get(f"{BASE}/templates", params={"limit": 2, "after": pages["next_after"]})).json()
    assert [i["name"] for i in pages["items"] + rest["items"]] == names


async def test_templates_are_isolated_between_projects(imaged: LocalBackend) -> None:
    image = await ready_image(imaged, raw_image())
    template = (await imaged.post(f"{BASE}/templates", body(image))).json()
    other = (await imaged.post("/api/v1/projects", {"name": "Other"})).json()["id"]

    guessed = await imaged.browser.get(f"/api/v1/projects/{other}/templates/{template['id']}")
    listed = (await imaged.browser.get(f"/api/v1/projects/{other}/templates")).json()

    assert guessed.status_code == 404
    assert listed["items"] == []
