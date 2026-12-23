"""
Failure cleanup for raw volume uploads.
"""

import asyncio
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from libvirtpy.xml.storage.pool import Pool

from virtbyte_agent.domain.operation_errors import UploadValidationError
from virtbyte_agent.services.volume_upload import VolumeUploader
from virtbyte_contracts.storage import VolumeUploadSpec


@pytest.mark.parametrize("data", [b"a", b"abc", b"ab", None])
async def test_bad_stream_removes_partial_volume(data: bytes | None) -> None:
    client = AsyncMock()
    pool_id = uuid4()
    client.lookup_pool.return_value = Pool(name="test", type="dir")
    stream = client.upload_pool_volume.return_value
    uploader = VolumeUploader(client, None)

    async def chunks() -> AsyncIterator[bytes]:
        if data is None:
            raise asyncio.CancelledError
        yield data

    with pytest.raises(asyncio.CancelledError if data is None else UploadValidationError):
        await uploader.upload_volume_content(VolumeUploadSpec(pool_id, "disk", 2, expected_sha256="0" * 64), chunks())

    stream.close.assert_awaited()
    client.delete_pool_volume.assert_awaited_with(pool_id, "disk")
    assert client.delete_pool_volume.await_count == 2
