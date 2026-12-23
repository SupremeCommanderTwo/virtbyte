"""
Test support for images: real qemu-img files and an upload helper.
"""

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from harness import LocalBackend

QEMU_IMG = "/usr/bin/qemu-img"
PROJECT = "01900000-0000-7000-8000-000000000002"
BASE = f"/api/v1/projects/{PROJECT}"
MIB = 1 << 20

needs_sandbox = pytest.mark.skipif(
    not (shutil.which("qemu-img") and shutil.which("bwrap")), reason="qemu-img and bubblewrap are required"
)

type Json = dict[str, Any]


def qemu(*arguments: str) -> None:
    """
    Run the host's qemu-img to build a fixture, outside any sandbox.

    :param arguments: its arguments.
    """
    subprocess.run([QEMU_IMG, *arguments], check=True, capture_output=True)


def describe(path: Path) -> Json:
    """
    Return ``qemu-img info`` for a file, run outside any sandbox.

    :param path: the image.
    """
    output = subprocess.run([QEMU_IMG, "info", "--output=json", str(path)], check=True, capture_output=True).stdout
    report: Json = json.loads(output)
    return report


def raw_image(size: int = MIB) -> bytes:
    """
    Return bytes qemu-img will probe as a raw image.

    :param size: the length.
    """
    return os.urandom(size)


def qcow2_image(directory: Path, *options: str, size: str = "8M") -> bytes:
    """
    Create a qcow2 file with the given qemu-img options and return its bytes.

    :param directory: where to build it.
    :param options: extra ``qemu-img create`` arguments.
    :param size: the virtual size.
    """
    path = directory / "built.qcow2"
    path.unlink(missing_ok=True)
    qemu("create", "-f", "qcow2", *options, str(path), size)
    return path.read_bytes()


async def reserve(local: LocalBackend, data: bytes, *, name: str = "base", claimed: str | None = None) -> Json:
    """
    Reserve an image version for ``data``.

    :param local: the running backend.
    :param data: the bytes that will be uploaded.
    :param name: the version's name.
    :param claimed: a checksum to declare instead of the real one.
    """
    response = await local.post(
        f"{BASE}/images", {"name": name, "sha256": claimed or hashlib.sha256(data).hexdigest(), "file_bytes": len(data)}
    )
    assert response.status_code == 202, response.text
    body: Json = response.json()
    return body


async def upload(
    local: LocalBackend, image: Json, data: bytes, *, content_type: str = "application/octet-stream"
) -> Any:
    """
    PUT the bytes of an image version with the CSRF proof.

    :param local: the running backend.
    :param image: the reserved version.
    :param data: the bytes.
    :param content_type: the request's content type.
    """
    session = (await local.browser.get("/auth/session")).json()
    return await local.browser.put(
        f"{BASE}/images/{image['id']}/content",
        content=data,
        headers={
            "content-type": content_type,
            "x-csrf-token": session["csrf_token"],
            "origin": "http://localhost:8000",
        },
    )


async def ready_image(local: LocalBackend, data: bytes, name: str = "base") -> Json:
    """
    Reserve, upload and validate an image until it is READY.

    :param local: the running backend.
    :param data: the bytes.
    :param name: the version's name.
    """
    image = await reserve(local, data, name=name)
    response = await upload(local, image, data)
    assert response.status_code == 200, response.text
    worker = local.services.image_worker
    assert worker is not None
    await worker.run_once()
    got: Json = (await local.browser.get(f"{BASE}/images/{image['id']}")).json()
    assert got["state"] == "READY", got
    return got
