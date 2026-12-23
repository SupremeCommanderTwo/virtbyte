"""
The agent's durable record of commands: what was accepted and what happened.

SQLite in WAL mode with full synchronous commits. A command is recorded before the
agent touches libvirt, so after a crash the agent knows it may have acted and
re-examines the guest instead of assuming nothing happened. There is no exactly-once
claim: a finished command answers again from the record, an interrupted one is
re-run against the actual power state.
"""

import hashlib
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from uuid import UUID

from virtbyte_agent.security.state import prepare_private_directory
from virtbyte_contracts.browser_media import MediaGrant
from virtbyte_contracts.commands import AttachedDiskSpec, CommandKind, CommandRequest, CommandResponse
from virtbyte_contracts.console import ConsoleGrant

__all__ = ["CommandJournal", "Proceed", "Rejected", "Replay"]

DATABASE_FILE: Final[str] = "commands.sqlite"
MAX_ENTRIES: Final[int] = 100_000
BUSY_TIMEOUT_SECONDS: Final[float] = 5.0
SCHEMA: Final[str] = """
CREATE TABLE IF NOT EXISTS commands (
    command_id TEXT PRIMARY KEY,
    request_hash BLOB NOT NULL,
    vm_id TEXT NOT NULL,
    response TEXT,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS restart_ready (
    command_id TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS deleted_vms (
    vm_id TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS bindings (
    vm_id TEXT PRIMARY KEY,
    libvirt_uuid TEXT NOT NULL UNIQUE,
    project_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    generation INTEGER NOT NULL,
    command_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS disk_ownership (
    disk_id TEXT PRIMARY KEY,
    source_vm_id TEXT NOT NULL,
    pool_uuid TEXT NOT NULL,
    volume_name TEXT NOT NULL,
    holder_vm_id TEXT,
    attachment_epoch INTEGER NOT NULL,
    state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS disk_cleanup_fences (
    source_vm_id TEXT PRIMARY KEY,
    fenced_by_command_id TEXT NOT NULL,
    fenced_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS cleaned_vms (
    vm_id TEXT PRIMARY KEY
);
"""


@dataclass(frozen=True, slots=True)
class Replay:
    """
    The command finished before; this is what it answered.
    """

    response: CommandResponse


@dataclass(frozen=True, slots=True)
class Rejected:
    """
    The command may never run, and retrying it cannot change that.
    """

    reason: str
    stage: str = "rejected"


@dataclass(frozen=True, slots=True)
class Proceed:
    """
    The command is recorded and the agent may act on it.
    """


type Beginning = Replay | Rejected | Proceed


class CommandJournal:
    """
    Accepts commands exactly as the VM's generation fencing allows.
    """

    def __init__(self, directory: Path) -> None:
        """
        Open the journal, creating it in a private directory.

        :param directory: where the database lives; must be private (mode 0700).
        :raises StateError: if the directory is unsafe.
        """
        prepare_private_directory(directory)
        path = directory / DATABASE_FILE
        self._lock = threading.Lock()
        self._database = sqlite3.connect(
            path, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None, check_same_thread=False
        )
        path.chmod(0o600)

        self._database.execute("PRAGMA journal_mode=WAL")
        self._database.execute("PRAGMA synchronous=FULL")
        self._database.executescript(SCHEMA)

    def begin(self, request: CommandRequest) -> Beginning:
        """
        Record a command before it runs, or say why it must not.

        :param request: the command.
        """
        digest = hashlib.sha256(request.model_dump_json().encode()).digest()
        with self._lock:
            self._database.execute("BEGIN IMMEDIATE")
            try:
                beginning = self._decide(request, digest)
            except BaseException:
                self._database.execute("ROLLBACK")
                raise
            self._database.execute("COMMIT")
        return beginning

    def finish(self, response: CommandResponse) -> None:
        """
        Record a command's final answer so a retry gets the same one.

        :param response: the terminal response; never a retryable one.
        """
        with self._lock:
            self._database.execute(
                "UPDATE commands SET response = ? WHERE command_id = ?",
                (response.model_dump_json(), str(response.command_id)),
            )

    def result(self, command_id: UUID) -> CommandResponse | None:
        """
        Return the durable terminal answer if the command has completed.

        :param command_id: Command identity.
        :return: Recorded answer or None.
        """
        with self._lock:
            row = self._database.execute(
                "SELECT response FROM commands WHERE command_id = ?", (str(command_id),)
            ).fetchone()

        if row is None or row[0] is None:
            return None

        return CommandResponse.model_validate_json(row[0])

    def restart_ready(self, command_id: UUID) -> bool:
        """
        Check whether the reboot has confirmed a stopped VM and may proceed to start.

        :param command_id: Journaled reboot identity.
        :return: Whether the stop phase was completed.
        """
        with self._lock:
            row = self._database.execute(
                "SELECT 1 FROM restart_ready WHERE command_id = ?", (str(command_id),)
            ).fetchone()

        return row is not None

    def mark_restart_ready(self, command_id: UUID) -> None:
        """
        Persist confirmation that the VM stopped before attempting to start it.

        :param command_id: Journaled reboot identity.
        """
        with self._lock:
            self._database.execute("INSERT OR IGNORE INTO restart_ready VALUES (?)", (str(command_id),))

    def console_refusal(self, grant: ConsoleGrant | MediaGrant) -> str | None:
        """
        Say why a console grant must be refused, or ``None`` if it may open.

        The VM must be bound here with exactly the grant's identity, not deleted, and
        the grant must not be older than the intent the journal already holds.

        :param grant: what the backend asks for.
        """
        with self._lock:
            row = self._database.execute(
                "SELECT libvirt_uuid, project_id, node_id, generation FROM bindings WHERE vm_id = ?",
                (str(grant.vm_id),),
            ).fetchone()

            gone = self._database.execute("SELECT 1 FROM deleted_vms WHERE vm_id = ?", (str(grant.vm_id),)).fetchone()
        if row is None or gone is not None:
            return "the VM is not bound to this node"

        identity = (str(grant.libvirt_uuid), str(grant.project_id), str(grant.node_id))
        if tuple(row[:3]) != identity:
            return "the VM is bound to a different guest or project"
        if grant.generation < row[3]:
            return "the grant is older than the VM's current intent"
        return None

    def mark_deleted(self, vm_id: UUID) -> None:
        """
        Record that a VM was deleted, so nothing but cleanup may touch it again.

        :param vm_id: the VM.
        """
        with self._lock:
            self._database.execute("INSERT OR IGNORE INTO deleted_vms VALUES (?)", (str(vm_id),))

    def mark_cleaned(self, vm_id: UUID) -> None:
        """
        Record that a deleted VM's retained volumes were removed by cleanup.

        :param vm_id: the deleted VM.
        """
        with self._lock:
            self._database.execute("INSERT OR IGNORE INTO cleaned_vms VALUES (?)", (str(vm_id),))

    def is_cleanup_fenced(self, vm_id: UUID) -> bool:
        """
        Tell whether source-VM cleanup is permanently fenced because a disk was reused.

        :param vm_id: the deleted source VM.
        """
        with self._lock:
            fenced = self._database.execute(
                "SELECT 1 FROM disk_cleanup_fences WHERE source_vm_id = ?", (str(vm_id),)
            ).fetchone()
            held = self._database.execute(
                "SELECT 1 FROM disk_ownership WHERE source_vm_id = ? AND holder_vm_id IS NOT NULL", (str(vm_id),)
            ).fetchone()
        return fenced is not None or held is not None

    def reserve_attached_disks(self, vm_id: UUID, command_id: UUID, disks: list[AttachedDiskSpec]) -> str | None:
        """
        Atomically validate and reserve attached retained disks before domain definition.

        :param vm_id: target VM reserving the disks.
        :param command_id: command reserving them.
        :param disks: attached disk descriptors.
        :return: refusal reason, or ``None`` if reserved and fenced.
        """
        if not disks:
            return None
        if len({d.disk_id for d in disks}) != len(disks):
            return "duplicate attached disk id in request"
        if len({(d.pool_uuid, d.volume_name) for d in disks}) != len(disks):
            return "duplicate attached volume in request"

        with self._lock:
            self._database.execute("BEGIN IMMEDIATE")
            try:
                refusal = self._reserve_disks_tx(vm_id, command_id, disks)
            except BaseException:
                self._database.execute("ROLLBACK")
                raise
            self._database.execute("COMMIT")
        return refusal

    def confirm_attached_disks(self, vm_id: UUID, disks: list[AttachedDiskSpec]) -> None:
        """
        Commit attached ownership state after libvirt domain definition succeeds.

        :param vm_id: target VM.
        :param disks: disks now present in the defined domain.
        """
        kept_ids = [str(d.disk_id) for d in disks]
        with self._lock:
            self._database.execute("BEGIN IMMEDIATE")
            try:
                for disk_id in kept_ids:
                    self._database.execute(
                        "UPDATE disk_ownership SET state = 'attached' WHERE disk_id = ? AND holder_vm_id = ?",
                        (disk_id, str(vm_id)),
                    )
                self._release_unlisted_disks_tx(vm_id, kept_ids)
            except BaseException:
                self._database.execute("ROLLBACK")
                raise
            self._database.execute("COMMIT")

    def release_reserved_disks(self, vm_id: UUID) -> None:
        """
        Release unconfirmed disk reservations for a failed pre-define attempt.

        :param vm_id: VM whose reserved rows should be released.
        """
        with self._lock:
            self._database.execute(
                "UPDATE disk_ownership SET holder_vm_id = NULL, state = 'detached'"
                " WHERE holder_vm_id = ? AND state = 'reserved'",
                (str(vm_id),),
            )

    def detach_vm_disks(self, vm_id: UUID) -> None:
        """
        Detach all attached retained disks held by a deleted VM without deleting volumes.

        :param vm_id: VM whose retained attachments are released.
        """
        with self._lock:
            self._database.execute(
                "UPDATE disk_ownership SET holder_vm_id = NULL, state = 'detached' WHERE holder_vm_id = ?",
                (str(vm_id),),
            )

    def close(self) -> None:
        """
        Close the database.
        """
        with self._lock:
            self._database.close()

    def _decide(self, request: CommandRequest, digest: bytes) -> Beginning:
        """
        Run inside the write transaction: fence, then record.

        :param request: the command.
        :param digest: the hash of its content.
        """
        known = self._database.execute(
            "SELECT request_hash, response FROM commands WHERE command_id = ?", (str(request.command_id),)
        ).fetchone()
        if known is not None:
            stored_hash, response = known
            if stored_hash != digest:
                return Rejected("the command id was used with different content")
            if response is not None:
                return Replay(CommandResponse.model_validate_json(response))

        if time.time() * 1000 > request.deadline_unix_ms:
            stage = "expired-unconfirmed" if known is not None else "expired"
            return Rejected("the command's deadline has passed", stage=stage)

        if known is not None:
            return self._fence(request, resuming=True) or Proceed()

        count = self._database.execute("SELECT count(*) FROM commands").fetchone()[0]
        if count >= MAX_ENTRIES:
            return Rejected("the command journal is full")

        refusal = self._fence(request)
        if refusal is not None:
            return refusal

        self._database.execute(
            "INSERT INTO commands VALUES (?, ?, ?, NULL, ?)",
            (str(request.command_id), digest, str(request.vm_id), int(time.time())),
        )
        return Proceed()

    def _fence(self, request: CommandRequest, *, resuming: bool = False) -> Rejected | None:
        """
        Bind or check the VM's identity and generation, in the transaction.

        :param request: command being admitted.
        :param resuming: require the exact binding of a previously admitted command.
        :return: why it is refused, or ``None`` after it was bound or advanced.
        """
        row = self._database.execute(
            "SELECT libvirt_uuid, project_id, node_id, generation, command_id FROM bindings WHERE vm_id = ?",
            (str(request.vm_id),),
        ).fetchone()
        identity = (str(request.libvirt_uuid), str(request.project_id), str(request.node_id))
        if resuming and (row is None or tuple(row[3:]) != (request.generation, str(request.command_id))):
            return Rejected("the VM no longer holds this command")

        if row is None:
            return self._bind(request, identity)

        gone = self._database.execute("SELECT 1 FROM deleted_vms WHERE vm_id = ?", (str(request.vm_id),)).fetchone()
        # A crash can separate mark_deleted from recording the final answer.
        own_delete = resuming and request.kind is CommandKind.DELETE and gone is not None
        if not own_delete and (gone is not None) != (request.kind is CommandKind.CLEANUP):
            return Rejected("the VM was deleted" if gone else "only a deleted VM's volumes can be cleaned up")
        if request.kind is CommandKind.CLEANUP:
            fenced = self._database.execute(
                "SELECT 1 FROM disk_cleanup_fences WHERE source_vm_id = ?", (str(request.vm_id),)
            ).fetchone()
            held = self._database.execute(
                "SELECT 1 FROM disk_ownership WHERE source_vm_id = ? AND holder_vm_id IS NOT NULL",
                (str(request.vm_id),),
            ).fetchone()
            if fenced is not None or held is not None:
                return Rejected("a retained disk from this VM has been reattached; cleanup is permanently retired")

        if tuple(row[:3]) != identity:
            return Rejected("the VM is bound to a different guest or project")
        if request.generation < row[3]:
            return Rejected("the command is older than the VM's current intent")
        if request.generation == row[3] and str(request.command_id) != row[4]:
            return Rejected("another command already holds this generation")

        self._database.execute(
            "UPDATE bindings SET generation = ?, command_id = ? WHERE vm_id = ?",
            (request.generation, str(request.command_id), str(request.vm_id)),
        )
        return None

    def _bind(self, request: CommandRequest, identity: tuple[str, str, str]) -> Rejected | None:
        """
        Create a VM's binding; only a claim may.

        :param request: a command for a VM with no binding.
        :param identity: its guest UUID, project and node as text.
        """
        if request.kind not in (
            CommandKind.CLAIM,
            CommandKind.PROVISION,
            CommandKind.VM_CLONE,
            CommandKind.FT_CONFIGURE,
        ):
            return Rejected("the VM has not been claimed on this node")

        taken = self._database.execute("SELECT 1 FROM bindings WHERE libvirt_uuid = ?", (identity[0],)).fetchone()
        if taken is not None:
            return Rejected("the guest is already bound to another VM")

        self._database.execute(
            "INSERT INTO bindings VALUES (?, ?, ?, ?, ?, ?)",
            (str(request.vm_id), *identity, request.generation, str(request.command_id)),
        )
        return None

    def _reserve_disks_tx(self, vm_id: UUID, command_id: UUID, disks: list[AttachedDiskSpec]) -> str | None:
        """
        Verify epochs, fences and ownership before recording reserved ledger rows.

        :param vm_id: target VM.
        :param command_id: reserving command.
        :param disks: disks to attach.
        """
        for disk in disks:
            refusal = self._check_single_disk_tx(vm_id, disk)
            if refusal is not None:
                return refusal

        now = int(time.time())
        for disk in disks:
            self._database.execute(
                "INSERT OR REPLACE INTO disk_ownership VALUES (?, ?, ?, ?, ?, ?, 'reserved')",
                (
                    str(disk.disk_id),
                    str(disk.source_vm_id),
                    str(disk.pool_uuid),
                    disk.volume_name,
                    str(vm_id),
                    disk.attachment_epoch,
                ),
            )
            self._database.execute(
                "INSERT OR IGNORE INTO disk_cleanup_fences VALUES (?, ?, ?)",
                (str(disk.source_vm_id), str(command_id), now),
            )
        return None

    def _check_single_disk_tx(self, vm_id: UUID, disk: AttachedDiskSpec) -> str | None:
        """
        Validate one attached disk against cleaned sources, volume collisions and epoch fencing.

        :param vm_id: target VM.
        :param disk: descriptor to check.
        """
        cleaned = self._database.execute(
            "SELECT 1 FROM cleaned_vms WHERE vm_id = ?", (str(disk.source_vm_id),)
        ).fetchone()
        if cleaned is not None:
            return "the source VM's retained volumes were already cleaned up"

        volume_row = self._database.execute(
            "SELECT disk_id FROM disk_ownership WHERE pool_uuid = ? AND volume_name = ?",
            (str(disk.pool_uuid), disk.volume_name),
        ).fetchone()
        if volume_row is not None and volume_row[0] != str(disk.disk_id):
            return "the storage volume is already registered under a different disk identity"

        row = self._database.execute(
            "SELECT source_vm_id, pool_uuid, volume_name, holder_vm_id, attachment_epoch, state"
            " FROM disk_ownership WHERE disk_id = ?",
            (str(disk.disk_id),),
        ).fetchone()
        if row is None:
            return None

        expected_identity = (str(disk.source_vm_id), str(disk.pool_uuid), disk.volume_name)
        if tuple(row[:3]) != expected_identity:
            return "disk ownership identity mismatch in agent ledger"

        holder, stored_epoch, state = row[3], int(row[4]), row[5]
        if holder is not None and holder != str(vm_id) and state == "attached":
            return "disk is currently attached to another VM"
        if holder == str(vm_id):
            return "stale attachment epoch" if disk.attachment_epoch < stored_epoch else None
        return "stale attachment epoch" if disk.attachment_epoch <= stored_epoch else None

    def _release_unlisted_disks_tx(self, vm_id: UUID, kept_ids: list[str]) -> None:
        """
        Mark previously held disks absent from ``kept_ids`` as detached.

        :param vm_id: target VM.
        :param kept_ids: disk IDs still attached to the VM.
        """
        kept = set(kept_ids)
        rows = self._database.execute(
            "SELECT disk_id FROM disk_ownership WHERE holder_vm_id = ?",
            (str(vm_id),),
        ).fetchall()
        for (disk_id,) in rows:
            if disk_id not in kept:
                self._database.execute(
                    "UPDATE disk_ownership SET holder_vm_id = NULL, state = 'detached' WHERE disk_id = ?",
                    (disk_id,),
                )
