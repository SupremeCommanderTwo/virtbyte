"""
Agent-host image normalization and upload cleanup through the real qemu-img tool.
"""

import asyncio
import hashlib
import shutil
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import HTTPException

from virtbyte_agent.integrations.image_validator import validate_and_normalize_image, validate_local_image

pytestmark = pytest.mark.skipif(shutil.which("qemu-img") is None, reason="qemu-img is required")


async def parts(data: bytes) -> AsyncIterator[bytes]:
    yield data[:512]
    yield data[512:]


async def test_upload_normalizes_and_returns_the_verified_artifact(tmp_path: Path) -> None:
    data = b"\0" * 4096
    result, workspace = await validate_and_normalize_image(
        parts(data), len(data), expected_sha256=hashlib.sha256(data).hexdigest(), work_root=tmp_path
    )
    assert result.source_format == "raw"
    assert result.virtual_bytes == len(data)
    assert result.path.parent == workspace
    assert result.path.name == "image.qcow2"
    assert result.file_bytes == result.path.stat().st_size
    assert result.sha256 == hashlib.sha256(result.path.read_bytes()).hexdigest()
    assert not (workspace / "source").exists()


@pytest.mark.parametrize(
    "declared,expected,detail", [(4095, None, "exceeded"), (4097, None, "Content-Length"), (4096, "a" * 64, "SHA-256")]
)
async def test_failed_upload_removes_workspace(
    tmp_path: Path, declared: int, expected: str | None, detail: str
) -> None:
    with pytest.raises(HTTPException) as error:
        await validate_and_normalize_image(parts(b"\0" * 4096), declared, expected_sha256=expected, work_root=tmp_path)
    assert error.value.status_code == 422
    assert detail in error.value.detail
    assert await asyncio.to_thread(lambda: list(tmp_path.iterdir())) == []


async def test_empty_source_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "empty"
    source.touch()
    with pytest.raises(HTTPException) as error:
        await validate_local_image(source, tmp_path)
    assert error.value.status_code == 422
