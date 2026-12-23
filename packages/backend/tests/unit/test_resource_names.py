"""
Name normalization rejects blank names consistently at the API boundary.
"""

from uuid import uuid4

import pytest
from pydantic import TypeAdapter, ValidationError

from virtbyte_backend.schemas.common import ResourceName
from virtbyte_backend.schemas.images import ImageReserve, ImageUrlPullRequest


def test_resource_name_is_trimmed_and_bounded() -> None:
    adapter = TypeAdapter(ResourceName)
    assert adapter.validate_python("  boot image  ") == "boot image"
    with pytest.raises(ValidationError):
        adapter.validate_python("x" * 129)


@pytest.mark.parametrize("name", ["", " ", "\t\n"])
def test_blank_image_names_are_rejected(name: str) -> None:
    with pytest.raises(ValidationError):
        ImageReserve(name=name, sha256="a" * 64, file_bytes=1)
    with pytest.raises(ValidationError):
        ImageUrlPullRequest(name=name, source_url="https://example.invalid/boot", node_id=uuid4(), pool_uuid=uuid4())
