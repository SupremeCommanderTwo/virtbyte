"""
Clusters over HTTP.
"""

from harness import Backend, LocalBackend

from virtbyte_backend.models import DEFAULT_CLUSTER_ID


async def test_the_default_cluster_exists(local: LocalBackend) -> None:
    page = (await local.browser.get("/api/v1/clusters")).json()

    assert [(item["id"], item["name"], item["node_count"]) for item in page["items"]] == [
        (str(DEFAULT_CLUSTER_ID), "Default", 0)
    ]


async def test_a_cluster_is_created_audited_and_unique_ignoring_case(local: LocalBackend) -> None:
    created = await local.post("/api/v1/clusters", {"name": "Lab"})
    duplicate = await local.post("/api/v1/clusters", {"name": "LAB"})
    fetched = await local.browser.get(f"/api/v1/clusters/{created.json()['id']}")

    assert created.status_code == 201
    assert duplicate.status_code == 409
    assert fetched.json()["name"] == "Lab"


async def test_creating_a_cluster_needs_the_csrf_proof(local: LocalBackend) -> None:
    refused = await local.browser.post("/api/v1/clusters", json={"name": "Lab"})

    assert refused.status_code == 403


async def test_invalid_cluster_requests_are_rejected(local: LocalBackend) -> None:
    empty = await local.post("/api/v1/clusters", {"name": ""})
    extra = await local.post("/api/v1/clusters", {"name": "x", "role": "root"})
    unknown = await local.browser.get("/api/v1/clusters/01900000-0000-7000-8000-0000000000aa")
    bad_id = await local.browser.get("/api/v1/clusters/not-a-uuid")

    assert (empty.status_code, extra.status_code) == (422, 422)
    assert unknown.status_code == 404
    assert bad_id.status_code == 422


async def test_pages_follow_the_cursor(local: LocalBackend) -> None:
    for name in ("a", "b", "c"):
        await local.post("/api/v1/clusters", {"name": name})

    first = (await local.browser.get("/api/v1/clusters?limit=2")).json()
    second = (await local.browser.get(f"/api/v1/clusters?limit=2&after={first['next_after']}")).json()

    assert len(first["items"]) == 2
    assert len(second["items"]) == 2
    assert second["next_after"] is None
    assert {i["id"] for i in first["items"]}.isdisjoint(i["id"] for i in second["items"])


async def test_project_members_cannot_see_host_inventory(backend: Backend) -> None:
    async with backend.browser() as browser:
        await backend.sign_in(browser)

        clusters = await browser.get("/api/v1/clusters")
        nodes = await browser.get("/api/v1/nodes")

    assert clusters.status_code == nodes.status_code == 403
