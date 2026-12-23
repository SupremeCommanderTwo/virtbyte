"""
Images: reserve, upload, sandboxed validation and READY.
"""

import asyncio
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from harness import LocalBackend
from image_support import (
    BASE,
    MIB,
    PROJECT,
    Json,
    describe,
    needs_sandbox,
    qcow2_image,
    qemu,
    raw_image,
    ready_image,
    reserve,
    upload,
)
from sqlalchemy import func, select

from virtbyte_backend.errors import UploadFencedError
from virtbyte_backend.models import ImageVersion
from virtbyte_backend.services.images import ImageService, ValidationClaim

pytestmark = needs_sandbox


async def fetch(local: LocalBackend, image: Json) -> Json:
    body: Json = (await local.browser.get(f"{BASE}/images/{image['id']}")).json()
    return body


def files_under(local: LocalBackend, directory: str) -> list[str]:
    store = local.services.images.store
    assert store is not None
    root = store.absolute(directory)
    return sorted(str(path.relative_to(root)) for path in root.rglob("*"))


async def test_a_raw_upload_is_normalized_into_a_ready_qcow2_artifact(imaged: LocalBackend) -> None:
    data = raw_image(MIB)

    image = await ready_image(imaged, data)

    store = imaged.services.images.store
    assert store is not None
    async with imaged.services.database.transaction() as session:
        row = await session.get(ImageVersion, UUID(image["id"]))
    assert row is not None and row.artifact_path is not None
    artifact = store.absolute(row.artifact_path)
    report = describe(artifact)
    assert report["format"] == "qcow2"
    assert report["virtual-size"] == image["virtual_bytes"] == MIB
    assert image["sha256"] == hashlib.sha256(artifact.read_bytes()).hexdigest()
    assert image["source_format"] == "raw"
    assert files_under(imaged, "uploads") == []
    assert files_under(imaged, "work") == []


async def test_a_qcow2_upload_is_accepted_and_keeps_its_virtual_size(imaged: LocalBackend, tmp_path: Path) -> None:
    image = await ready_image(imaged, qcow2_image(tmp_path, size="16M"))

    assert image["source_format"] == "qcow2"
    assert image["virtual_bytes"] == 16 * MIB


async def test_the_api_never_exposes_storage_paths(imaged: LocalBackend) -> None:
    image = await ready_image(imaged, raw_image())

    assert not {"source_path", "artifact_path"} & set(image)
    assert "/" not in json.dumps(image).replace("://", "")


@pytest.mark.parametrize("trailing", [1, -1])
async def test_a_body_of_another_length_than_reserved_fails_the_version(imaged: LocalBackend, trailing: int) -> None:
    data = raw_image(1000)
    image = await reserve(imaged, data)

    response = await upload(imaged, image, data[: len(data) + trailing] + b"x" * max(trailing, 0))

    failed = await fetch(imaged, image)
    assert response.status_code == 200
    assert (failed["state"], failed["error_code"]) == ("FAILED", "size_mismatch")
    assert files_under(imaged, "uploads") == []


async def test_a_checksum_mismatch_fails_and_the_version_can_be_uploaded_again(imaged: LocalBackend) -> None:
    good = raw_image(2000)
    image = await reserve(imaged, good)

    await upload(imaged, image, raw_image(2000))
    failed = await fetch(imaged, image)
    await upload(imaged, image, good)
    worker = imaged.services.image_worker
    assert worker is not None
    await worker.run_once()

    assert failed["error_code"] == "checksum_mismatch"
    assert (await fetch(imaged, image))["state"] == "READY"


async def test_a_ready_version_cannot_be_overwritten(imaged: LocalBackend) -> None:
    data = raw_image()
    image = await ready_image(imaged, data)

    again = await upload(imaged, image, data)

    assert again.status_code == 409
    assert (await fetch(imaged, image))["state"] == "READY"


async def test_only_octet_streams_from_platform_admins_are_accepted(imaged: LocalBackend) -> None:
    data = raw_image()
    image = await reserve(imaged, data)

    wrong_type = await upload(imaged, image, data, content_type="application/json")

    assert wrong_type.status_code == 415


@pytest.mark.parametrize(
    ("options", "code"),
    [
        (("-b", "/etc/hostname", "-F", "raw"), "backing_file"),
        (("-o", "data_file=/nonexistent/extern.raw"), "external_data_file"),
    ],
)
async def test_dangerous_qcow2_features_are_refused(
    imaged: LocalBackend, tmp_path: Path, options: tuple[str, ...], code: str
) -> None:
    flat = list(options)
    if flat[0] == "-o":
        flat = ["-o", f"data_file={tmp_path / 'extern.raw'}"]
    data = qcow2_image(tmp_path, *flat)
    image = await reserve(imaged, data)
    await upload(imaged, image, data)
    worker = imaged.services.image_worker
    assert worker is not None

    await worker.run_once()

    refused = await fetch(imaged, image)
    assert (refused["state"], refused["error_code"]) == ("FAILED", code)
    assert files_under(imaged, "uploads") == []
    assert files_under(imaged, "artifacts") == []


async def test_internal_snapshots_and_other_formats_are_refused(imaged: LocalBackend, tmp_path: Path) -> None:
    built = tmp_path / "snap.qcow2"
    qemu("create", "-f", "qcow2", str(built), "4M")
    qemu("snapshot", "-c", "s1", str(built))
    vmdk = tmp_path / "x.vmdk"
    qemu("create", "-f", "vmdk", str(vmdk), "4M")
    worker = imaged.services.image_worker
    assert worker is not None

    results = []
    for data in (built.read_bytes(), vmdk.read_bytes()):
        image = await reserve(imaged, data)
        await upload(imaged, image, data)
        await worker.run_once()
        results.append((await fetch(imaged, image))["error_code"])

    assert results == ["internal_snapshots", "unsupported_format"]


async def test_a_truncated_qcow2_is_refused(imaged: LocalBackend, tmp_path: Path) -> None:
    data = qcow2_image(tmp_path)[:40]
    image = await reserve(imaged, data)
    await upload(imaged, image, data)
    worker = imaged.services.image_worker
    assert worker is not None

    await worker.run_once()

    assert (await fetch(imaged, image))["state"] == "FAILED"


async def test_concurrent_uploads_of_one_version_let_one_proceed(imaged: LocalBackend) -> None:
    data = raw_image(MIB)
    image = await reserve(imaged, data)

    responses = await asyncio.gather(*(upload(imaged, image, data) for _ in range(4)))

    codes = sorted(response.status_code for response in responses)
    assert codes.count(200) == 1
    assert set(codes) <= {200, 409, 429}


async def test_an_expired_upload_fails_and_a_late_uploader_cannot_publish(imaged: LocalBackend) -> None:
    data = raw_image()
    image = await reserve(imaged, data)
    ticket = await imaged.services.images.begin_upload(UUID(PROJECT), UUID(image["id"]))
    worker = imaged.services.image_worker
    assert worker is not None

    imaged.clock.advance(timedelta(minutes=7))
    await worker.run_once()

    with pytest.raises(UploadFencedError):
        await imaged.services.images.finish_upload(ticket, None, "upload_incomplete")
    assert (await fetch(imaged, image))["error_code"] == "upload_expired"


async def test_a_stale_validation_claim_cannot_publish(imaged: LocalBackend) -> None:
    data = raw_image()
    image = await reserve(imaged, data)
    await upload(imaged, image, data)
    service = imaged.services.images

    first = await service.claim_validation()
    imaged.clock.advance(timedelta(minutes=20))
    second = await service.claim_validation()

    assert first is not None and second is not None
    assert second.epoch == first.epoch + 1
    with pytest.raises(UploadFencedError):
        await service.fail_validation(first, "corrupt")
    await service.fail_validation(second, "corrupt")


async def test_project_limits_on_versions_and_reserved_bytes(imaged: LocalBackend) -> None:
    for number in range(64):
        await reserve(imaged, bytes([number]) * 10, name=f"v{number}")

    over = await imaged.post(f"{BASE}/images", {"name": "x", "sha256": "0" * 64, "file_bytes": 10})

    assert over.status_code == 409


async def test_reserved_bytes_are_limited_per_project(imaged: LocalBackend) -> None:
    for number in range(8):
        response = await imaged.post(
            f"{BASE}/images", {"name": f"big{number}", "sha256": "1" * 64, "file_bytes": 1 << 30}
        )
        assert response.status_code == 202

    over = await imaged.post(f"{BASE}/images", {"name": "x", "sha256": "0" * 64, "file_bytes": 1})

    assert over.status_code == 409


async def test_lists_filter_literally_inside_the_project_and_page(imaged: LocalBackend) -> None:
    ready = await ready_image(imaged, raw_image(), name="Debian 12")
    await reserve(imaged, raw_image(), name="100%_done")
    await reserve(imaged, raw_image(), name="debian pending")

    async def names(**query: object) -> list[str]:
        page = (await imaged.browser.get(f"{BASE}/images", params=query)).json()  # type: ignore[arg-type]
        return [item["name"] for item in page["items"]]

    assert await names(search="DEBIAN") == ["Debian 12", "debian pending"]
    assert await names(search="%") == ["100%_done"]
    assert await names(search="_") == ["100%_done"]
    assert await names(search=ready["id"][:13]) == ["Debian 12"]
    assert await names(ready_only="true") == ["Debian 12"]
    first = (await imaged.browser.get(f"{BASE}/images", params={"limit": 2})).json()
    rest = (await imaged.browser.get(f"{BASE}/images", params={"limit": 2, "after": first["next_after"]})).json()
    assert len(first["items"]) + len(rest["items"]) == 3


async def test_an_image_of_another_project_is_not_reachable(imaged: LocalBackend) -> None:
    other = (await imaged.post("/api/v1/projects", {"name": "Other"})).json()["id"]
    image = await ready_image(imaged, raw_image())

    guessed = await imaged.browser.get(f"/api/v1/projects/{other}/images/{image['id']}")
    uploaded = await upload_to(imaged, other, image)

    assert guessed.status_code == 404
    assert uploaded.status_code == 404


async def upload_to(local: LocalBackend, project: str, image: Json) -> httpx.Response:
    session = (await local.browser.get("/auth/session")).json()
    return await local.browser.put(
        f"/api/v1/projects/{project}/images/{image['id']}/content",
        content=b"x",
        headers={
            "content-type": "application/octet-stream",
            "x-csrf-token": session["csrf_token"],
            "origin": "http://localhost:8000",
        },
    )


async def test_without_image_storage_mutations_are_unavailable(local: LocalBackend) -> None:
    response = await local.post(f"{BASE}/images", {"name": "x", "sha256": "0" * 64, "file_bytes": 1})
    listing = await local.browser.get(f"{BASE}/images")

    assert response.status_code == 503
    assert listing.status_code == 200


async def test_the_database_refuses_a_ready_version_without_a_descriptor(imaged: LocalBackend) -> None:
    image = await reserve(imaged, raw_image())

    from sqlalchemy import update
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError):
        async with imaged.services.database.transaction() as session:
            await session.execute(
                update(ImageVersion).where(ImageVersion.id == UUID(image["id"])).values(state="READY")
            )
    async with imaged.services.database.transaction() as session:
        count = await session.scalar(select(func.count()).select_from(ImageVersion))
    assert count == 1


async def test_the_worker_loop_validates_when_woken_and_survives_a_failing_round(
    imaged: LocalBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = imaged.services.image_worker
    assert worker is not None
    data = raw_image()
    image = await reserve(imaged, data)
    await upload(imaged, image, data)
    original = ImageService.claim_validation
    failures = {"left": 1}

    async def flaky(service: ImageService) -> ValidationClaim | None:
        if failures["left"]:
            failures["left"] -= 1
            raise RuntimeError("database hiccup")
        return await original(service)

    monkeypatch.setattr(ImageService, "claim_validation", flaky)
    worker.start()
    worker.wake()
    for _ in range(200):
        if (await fetch(imaged, image))["state"] == "READY":
            break
        await asyncio.sleep(0.02)
    await worker.stop()

    assert failures["left"] == 0
    assert (await fetch(imaged, image))["state"] == "READY"


async def test_a_validation_fenced_midway_leaves_the_newer_claim_alone(imaged: LocalBackend) -> None:
    worker = imaged.services.image_worker
    assert worker is not None
    data = raw_image()
    image = await reserve(imaged, data)
    await upload(imaged, image, data)
    service = imaged.services.images
    stale = await service.claim_validation()
    assert stale is not None
    imaged.clock.advance(timedelta(minutes=20))
    current = await service.claim_validation()
    assert current is not None

    await worker._validate(stale)

    assert (await fetch(imaged, image))["state"] == "VALIDATING"
    assert files_under(imaged, "artifacts") == []
    await worker._validate(current)
    assert (await fetch(imaged, image))["state"] == "READY"
