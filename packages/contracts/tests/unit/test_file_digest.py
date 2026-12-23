"""
Shared artifact hashing and bounded stream-copy behavior.
"""

import hashlib
from collections.abc import AsyncIterator
from io import BytesIO
from pathlib import Path

import pytest

from virtbyte_contracts.file_digest import (
    HASH_BLOCK_BYTES,
    StreamSizeError,
    copy_hashed_stream,
    sha256_file,
    sha256_stream,
)
from virtbyte_contracts.image_report import format_data


async def chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


@pytest.mark.parametrize("data", [b"", b"abc", b"x" * (HASH_BLOCK_BYTES + 5)])
def test_file_hash_matches_the_bytes_read(tmp_path: Path, data: bytes) -> None:
    path = tmp_path / "artifact"
    path.write_bytes(data)
    assert sha256_file(path) == (hashlib.sha256(data).hexdigest(), len(data))


def test_stream_hash_respects_the_current_position() -> None:
    handle = BytesIO(b"prefix-data")
    handle.seek(7)
    assert sha256_stream(handle) == (hashlib.sha256(b"data").hexdigest(), 4)
    assert not handle.closed


async def test_copy_hashes_exactly_the_bytes_written() -> None:
    handle = BytesIO()
    result = await copy_hashed_stream(chunks(b"a", b"bc"), handle, 3)
    assert result == (hashlib.sha256(b"abc").hexdigest(), 3)
    assert handle.getvalue() == b"abc"
    assert not handle.closed


async def test_copy_refuses_oversized_chunk_before_writing() -> None:
    handle = BytesIO()
    with pytest.raises(StreamSizeError):
        await copy_hashed_stream(chunks(b"ab", b"cd"), handle, 3)
    assert handle.getvalue() == b"ab"
    assert not handle.closed


@pytest.mark.parametrize("report", [{}, {"format-specific": None}, {"format-specific": {"data": None}}])
def test_absent_image_metadata_is_empty(report: dict[str, object]) -> None:
    assert format_data(report) == {}


@pytest.mark.parametrize("report", [{"format-specific": "bad"}, {"format-specific": {"data": "bad"}}])
def test_invalid_metadata_is_rejected(report: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="invalid format-specific image"):
        format_data(report)


def test_image_metadata_is_retained() -> None:
    assert format_data({"format-specific": {"data": {"corrupt": True}}}) == {"corrupt": True}
