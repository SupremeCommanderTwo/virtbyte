"""
Isolate batch failures and select snapshot mode from observed state.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.domain.principals import LOCAL_OPERATOR
from virtbyte_backend.errors import InvalidRequestError, NotAuthorizedError
from virtbyte_backend.models import ManagedVm
from virtbyte_backend.schemas.snapshots import SnapshotAccepted
from virtbyte_backend.services.vm_dispatch import BulkVmExecution, BulkVmExecutor, BulkVmItem


async def test_mixed_batch_keeps_accepted_snapshot_and_orders_skips() -> None:
    project_id = uuid4()
    vms = [
        ManagedVm(id=uuid4(), name=name, generation=1, desired_power="stopped")
        for name in ("denied", "busy", "running")
    ]
    items = [BulkVmItem(vm, "running", "snapshot", "batch", f"key-{vm.id}") for vm in vms]
    projects = AsyncMock()
    projects.require_resource_permission.side_effect = [NotAuthorizedError("denied"), None, None]
    session = MagicMock()
    snapshots = AsyncMock()
    accepted = SnapshotAccepted(task_id=uuid4(), vm_id=vms[-1].id, snapshot_id=uuid4(), task_url="/task", replayed=True)
    snapshots.create.side_effect = [InvalidRequestError("busy"), accepted]
    executor = BulkVmExecutor(session, projects, AsyncMock(), AsyncMock(), snapshots)

    queued, skipped = await executor.execute(
        project_id,
        items,
        BulkVmExecution(
            principal=LOCAL_OPERATOR,
            audit=AuditContext("test", "batch"),
            now=datetime.now(UTC),
            reason="test",
            snapshot_prefix="daily",
        ),
    )
    assert queued == [accepted]
    assert [s.vm_name for s in skipped] == ["denied", "busy"]
    assert session.begin_nested.call_count == 2
    assert snapshots.create.await_args.kwargs["body"].live is True
    assert snapshots.create.await_args.kwargs["context"].key == items[-1].key
