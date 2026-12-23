"""
Select artifact sources without contacting a hypervisor.
"""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.workers.tasks import artifacts
from virtbyte_backend.workers.tasks.delivery import ExistingPool, LocalFile, RemoteVolume, Unavailable


@pytest.mark.parametrize("label", ["image", "ISO"])
async def test_shared_then_remote_then_revoked(label: str) -> None:
    target, shared = uuid4(), uuid4()
    source = MagicMock(node_id=uuid4(), pool_uuid=uuid4(), volume_name="v")
    ops, nodes = AsyncMock(), AsyncMock()
    session = AsyncMock()

    with (
        patch.object(artifacts, "StorageOpsRepository", return_value=ops),
        patch.object(artifacts, "NodeRepository", return_value=nodes),
    ):
        ops.find_node_by_pool_uuid.return_value = None
        ops.get_pool_by_node_uuid.return_value = MagicMock(shared_key="shared")
        ops.find_shared_pool_on_node.return_value = MagicMock(pool_uuid=shared)
        plan = await artifacts._resolve_transfer(
            session, None, source, artifacts._ArtifactRequest("aa", 123, target, label)
        )
        assert plan == ExistingPool(shared)
        client = AsyncMock()
        await artifacts.upload_artifact(client, "test", b"pin", plan)
        client.ensure_image.assert_not_awaited()

        ops.find_shared_pool_on_node.return_value = None
        nodes.get.return_value = MagicMock(revoked=False, endpoint="test", certificate_sha256=b"check")
        plan = await artifacts._resolve_transfer(
            session, None, source, artifacts._ArtifactRequest("aa", 123, target, label)
        )
        assert isinstance(plan, RemoteVolume)
        assert plan.remote.pin == b"check"

        nodes.get.return_value.revoked = True
        plan = await artifacts._resolve_transfer(
            session, None, source, artifacts._ArtifactRequest("aa", 123, target, label)
        )
        assert isinstance(plan, Unavailable)
        with pytest.raises(AgentError, match=label):
            await artifacts.upload_artifact(client, "test", b"pin", plan)


@pytest.mark.parametrize("label", ["image", "ISO"])
async def test_missing_and_local_artifacts(label: str) -> None:
    store = MagicMock()
    store.absolute.return_value = Path("/example")
    source = MagicMock(artifact_path="sample", pool_uuid=None, volume_name=None)
    session = AsyncMock()
    for row in [None, source]:
        plan = await artifacts._resolve_transfer(session, None, row, artifacts._ArtifactRequest("aa", 123, None, label))
        assert isinstance(plan, Unavailable)

    plan = await artifacts._resolve_transfer(session, store, source, artifacts._ArtifactRequest("aa", 123, None, label))
    assert plan == LocalFile("aa", 123, Path("/example"))
