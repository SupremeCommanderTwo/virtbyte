"""
What a finished command means for its VM, the VM's disks and its snapshots.

A failed provisioning keeps its reservations and marks the disks for recovery: the
volumes or the domain may exist, so nothing is released automatically.
"""

from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import ManagedVm, OperationTask
from virtbyte_backend.services.settlement.compute_rules import (
    bound,
    cleaned,
    configured,
    deleted,
    provisioned,
    vm_cloned,
)
from virtbyte_backend.services.settlement.context import SettlementOutcome, SettlementRepos
from virtbyte_backend.services.settlement.resilience_rules import (
    ft_configured,
    hot_plugged_cpu_mem,
    hot_plugged_device,
    live_migrated,
)
from virtbyte_backend.services.settlement.storage_rules import (
    backup_created,
    backup_deleted,
    backup_restored,
    disk_moved,
    disk_resized,
    ova_exported,
    reverted,
    snapshot_created,
    snapshot_deleted,
)
from virtbyte_contracts.commands import CommandKind

__all__ = ["SETTLED_ON_FAILURE", "Settlement"]

# Provisioning, configure, snapshot, backup, export and online-op tasks settle terminal states on failure too.
SETTLED_ON_FAILURE = (
    CommandKind.PROVISION,
    CommandKind.CONFIGURE,
    CommandKind.SNAPSHOT_CREATE,
    CommandKind.SNAPSHOT_DELETE,
    CommandKind.BACKUP_CREATE,
    CommandKind.BACKUP_RESTORE,
    CommandKind.BACKUP_DELETE,
    CommandKind.DISK_MOVE,
    CommandKind.OVA_EXPORT,
    CommandKind.HOT_PLUG_CPU_MEM,
    CommandKind.HOT_PLUG_DEVICE,
    CommandKind.DISK_RESIZE,
    CommandKind.VM_CLONE,
    CommandKind.LIVE_MIGRATE,
    CommandKind.FT_CONFIGURE,
)

type Rule = Callable[
    [SettlementRepos, ManagedVm, OperationTask, SettlementOutcome],
    Awaitable[None],
]

_RULES: dict[CommandKind, Rule] = {
    CommandKind.CLAIM: bound,
    CommandKind.PROVISION: provisioned,
    CommandKind.CONFIGURE: configured,
    CommandKind.DELETE: deleted,
    CommandKind.CLEANUP: cleaned,
    CommandKind.SNAPSHOT_CREATE: snapshot_created,
    CommandKind.SNAPSHOT_DELETE: snapshot_deleted,
    CommandKind.SNAPSHOT_REVERT: reverted,
    CommandKind.BACKUP_RESTORE: backup_restored,
    CommandKind.BACKUP_DELETE: backup_deleted,
    CommandKind.DISK_MOVE: disk_moved,
    CommandKind.HOT_PLUG_CPU_MEM: hot_plugged_cpu_mem,
    CommandKind.HOT_PLUG_DEVICE: hot_plugged_device,
    CommandKind.DISK_RESIZE: disk_resized,
    CommandKind.VM_CLONE: vm_cloned,
    CommandKind.LIVE_MIGRATE: live_migrated,
    CommandKind.FT_CONFIGURE: ft_configured,
}


type ResourceRule = Callable[[SettlementRepos, OperationTask, SettlementOutcome], Awaitable[None]]
_RESOURCE_RULES: dict[CommandKind, ResourceRule] = {
    CommandKind.BACKUP_CREATE: backup_created,
    CommandKind.OVA_EXPORT: ova_exported,
}


class Settlement:
    """
    Applies the outcome of a finished task to the rows it concerns.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Create the settlement over the engine's transaction.

        :param session: the transaction that holds the task's row lock.
        """
        self._repos = SettlementRepos(session)

    async def settle(self, task: OperationTask, outcome: SettlementOutcome) -> None:
        """
        Record what a finished command means for the VM and related resources.

        :param task: finished task.
        :param outcome: terminal status, observation time and optional agent response.
        """
        vm = await self._repos.vms.get(task.vm_id)
        if vm is None:
            return

        kind = CommandKind(task.kind)
        resource_rule = _RESOURCE_RULES.get(kind)
        if resource_rule is not None:
            await resource_rule(self._repos, task, outcome)
            return

        rule = _RULES.get(kind)
        if rule is not None:
            await rule(self._repos, vm, task, outcome)
