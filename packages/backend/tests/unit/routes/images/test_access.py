"""
Roles on images and templates: members read, only platform admins write.
"""

from uuid import UUID, uuid4

from harness import ORIGIN, Backend
from image_support import BASE, PROJECT, needs_sandbox

from virtbyte_backend.domain.identity_inputs import MembershipAssignment
from virtbyte_backend.domain.role_defaults import ROLE_OPERATOR_ID, ROLE_VIEWER_ID

pytestmark = needs_sandbox


async def test_viewers_read_but_only_platform_admins_reserve_upload_or_template(backend: Backend) -> None:
    outsider = backend.browser()
    viewer = backend.browser()
    operator = backend.browser()
    results: dict[str, int] = {}
    try:
        for browser, name, role_id in (
            (outsider, "outsider", None),
            (viewer, "viewer", ROLE_VIEWER_ID),
            (operator, "operator", ROLE_OPERATOR_ID),
        ):
            await backend.sign_in(browser, subject=name, name=name)
            user = next(u for u in await backend.services.identity.list_users() if u.subject == name)
            if role_id:
                await backend.services.identity.set_member(
                    user.id, UUID(PROJECT), MembershipAssignment(role_id), actor="t"
                )

        async def post(browser: object, path: str, body: object) -> int:
            token = (await browser.get("/auth/session")).json()["csrf_token"]  # type: ignore[attr-defined]
            response = await browser.post(  # type: ignore[attr-defined]
                path, json=body, headers={"x-csrf-token": token, "origin": ORIGIN}
            )
            return int(response.status_code)

        reserve = {"name": "x", "sha256": "0" * 64, "file_bytes": 1}
        template = {"name": "t", "image_version_id": str(uuid4()), "vcpus": 1, "memory_mib": 64, "disk_gib": 1}
        results["outsider reads images"] = (await outsider.get(f"{BASE}/images")).status_code
        results["viewer reads images"] = (await viewer.get(f"{BASE}/images")).status_code
        results["viewer reads templates"] = (await viewer.get(f"{BASE}/templates")).status_code
        results["operator reserves"] = await post(operator, f"{BASE}/images", reserve)
        results["operator templates"] = await post(operator, f"{BASE}/templates", template)
    finally:
        for browser in (outsider, viewer, operator):
            await browser.aclose()

    assert results == {
        "outsider reads images": 404,
        "viewer reads images": 200,
        "viewer reads templates": 200,
        "operator reserves": 403,
        "operator templates": 403,
    }
