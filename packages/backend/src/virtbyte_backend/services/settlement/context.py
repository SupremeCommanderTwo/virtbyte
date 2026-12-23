"""
Shared repository bundle and helpers for task settlement rules.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.models import ManagedVm
from virtbyte_backend.repositories.backups import BackupRepository
from virtbyte_backend.repositories.resilience import ResilienceRepository
from virtbyte_backend.repositories.snapshots import SnapshotRepository
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.storage_ops import StorageOpsRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_contracts.commands import CommandResponse

__all__ = ["MIB", "SettlementOutcome", "SettlementRepos"]

MIB: Final[int] = 1 << 20


@dataclass(frozen=True, slots=True)
class SettlementOutcome:
    """
    Success status, observation time and optional agent response of a finished command.
    """

    succeeded: bool
    now: datetime
    response: CommandResponse | None = None


class SettlementRepos:
    """
    Holds the transaction-scoped repositories used by settlement rules.
    """

    def __init__(self, session: AsyncSession) -> None:
        """
        Bind settlement repositories to the engine's transaction session.

        :param session: the transaction holding the task's row lock.
        """
        self.vms = ManagedVmRepository(session)
        self.backups = BackupRepository(session)
        self.snapshots = SnapshotRepository(session)

        self.storage = StorageRepository(session)
        self.ops = StorageOpsRepository(session)
        self.resilience = ResilienceRepository(session)

    async def set_disks(self, vm: ManagedVm, only: str | None, state: str) -> None:
        """
        Move a VM's disks to ``state``.

        :param vm: the VM.
        :param only: move only disks in this state, or every disk if ``None``.
        :param state: the new state.
        """
        for disk in await self.vms.disks(vm.id, state=only):
            disk.state = state
