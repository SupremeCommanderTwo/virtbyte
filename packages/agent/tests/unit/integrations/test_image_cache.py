"""
The agent's verified image cache.
"""

import hashlib
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from virtbyte_agent.integrations.image_cache import ImageCache, ImageCacheError
from virtbyte_agent.security.state import StateError


async def body(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def test_a_verified_upload_is_kept_and_found(tmp_path: Path) -> None:
    cache = ImageCache(tmp_path / "cache")
    data = b"hello world"

    await cache.store(digest(data), len(data), body(b"hello ", b"world"))

    assert cache.verified_size(digest(data)) == len(data)
    assert cache.verified_size(digest(b"other")) is None


@pytest.mark.parametrize("parts", [(b"short",), (b"hello worldX",), (b"hello wor1d",)])
async def test_an_upload_that_is_short_long_or_corrupt_is_discarded(tmp_path: Path, parts: tuple[bytes, ...]) -> None:
    cache = ImageCache(tmp_path / "cache")
    data = b"hello world"

    with pytest.raises(ImageCacheError):
        await cache.store(digest(data), len(data), body(*parts))

    assert cache.verified_size(digest(data)) is None
    assert list((tmp_path / "cache").iterdir()) == []


async def test_a_damaged_entry_is_removed_when_it_is_next_used(tmp_path: Path) -> None:
    cache = ImageCache(tmp_path / "cache")
    data = b"hello world"
    await cache.store(digest(data), len(data), body(data))
    cache.path(digest(data)).write_bytes(b"hello w0rld")

    assert cache.verified_size(digest(data)) is None
    assert not cache.path(digest(data)).exists()


def test_only_sha256_digests_name_entries(tmp_path: Path) -> None:
    cache = ImageCache(tmp_path / "cache")

    for bad in ("../x", "abc", "A" * 64, ""):
        with pytest.raises(ImageCacheError):
            cache.path(bad)


def test_the_directory_must_be_private(tmp_path: Path) -> None:
    loose = tmp_path / "loose"
    loose.mkdir()
    loose.chmod(0o755)

    with pytest.raises(StateError):
        ImageCache(loose)
