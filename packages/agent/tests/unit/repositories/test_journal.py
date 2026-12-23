"""
The command journal: fencing, replay and durability.
"""

import os
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from virtbyte_agent.repositories import journal as journal_module
from virtbyte_agent.repositories.journal import CommandJournal, Proceed, Rejected, Replay
from virtbyte_agent.security.state import StateError
from virtbyte_contracts.commands import CommandKind, CommandOutcome, CommandRequest, CommandResponse

NODE, PROJECT, VM, GUEST = (uuid4() for _ in range(4))


def request(
    kind: CommandKind = CommandKind.CLAIM,
    *,
    generation: int = 1,
    command_id: UUID | None = None,
    vm_id: UUID = VM,
    guest: UUID = GUEST,
) -> CommandRequest:
    return CommandRequest(
        command_id=command_id or uuid4(),
        kind=kind,
        node_id=NODE,
        project_id=PROJECT,
        vm_id=vm_id,
        libvirt_uuid=guest,
        generation=generation,
        deadline_unix_ms=2_000_000_000_000,
    )


def done(command: CommandRequest) -> CommandResponse:
    return CommandResponse(command_id=command.command_id, outcome=CommandOutcome.SUCCEEDED, stage="ok")


@pytest.fixture
def journal(tmp_path: Path) -> Iterator[CommandJournal]:
    opened = CommandJournal(tmp_path / "operations")
    yield opened
    opened.close()


def test_a_claim_binds_the_vm_and_later_commands_advance_its_generation(journal: CommandJournal) -> None:
    claim = request()
    start = request(CommandKind.START, generation=2)

    assert isinstance(journal.begin(claim), Proceed)
    assert isinstance(journal.begin(start), Proceed)


def test_a_vm_that_was_never_claimed_accepts_nothing_else(journal: CommandJournal) -> None:
    outcome = journal.begin(request(CommandKind.START, generation=2))

    assert isinstance(outcome, Rejected)


def test_a_finished_command_answers_again_without_running_again(journal: CommandJournal) -> None:
    claim = request()
    journal.begin(claim)
    journal.finish(done(claim))

    again = journal.begin(claim)

    assert isinstance(again, Replay)
    assert again.response == done(claim)


def test_an_interrupted_command_is_run_again_not_replayed(journal: CommandJournal) -> None:
    claim = request()
    journal.begin(claim)

    assert isinstance(journal.begin(claim), Proceed)


def test_a_command_id_cannot_be_reused_with_other_content(journal: CommandJournal) -> None:
    claim = request()
    journal.begin(claim)
    altered = claim.model_copy(update={"generation": 5})

    assert isinstance(journal.begin(altered), Rejected)


def test_stale_and_conflicting_generations_are_rejected(journal: CommandJournal) -> None:
    journal.begin(request())
    journal.begin(request(CommandKind.START, generation=3))

    stale = journal.begin(request(CommandKind.SHUTDOWN, generation=2))
    rival = journal.begin(request(CommandKind.SHUTDOWN, generation=3))

    assert isinstance(stale, Rejected)
    assert isinstance(rival, Rejected)


def test_one_guest_cannot_serve_two_vms_and_a_vm_keeps_its_guest(journal: CommandJournal) -> None:
    journal.begin(request())

    second_vm = journal.begin(request(vm_id=uuid4()))
    other_guest = journal.begin(request(CommandKind.START, generation=2, guest=uuid4()))

    assert isinstance(second_vm, Rejected)
    assert isinstance(other_guest, Rejected)


def test_the_record_survives_a_restart(tmp_path: Path) -> None:
    directory = tmp_path / "operations"
    first = CommandJournal(directory)
    claim = request()
    first.begin(claim)
    first.finish(done(claim))
    first.close()

    second = CommandJournal(directory)

    replayed = second.begin(claim)
    unclaimed = second.begin(request(CommandKind.START, generation=1))
    second.close()
    assert isinstance(replayed, Replay)
    assert isinstance(unclaimed, Rejected)
    assert (directory / "commands.sqlite").stat().st_mode & 0o777 == 0o600


def test_a_full_journal_accepts_no_new_commands(journal: CommandJournal, monkeypatch: pytest.MonkeyPatch) -> None:
    journal.begin(request())
    monkeypatch.setattr(journal_module, "MAX_ENTRIES", 1)

    assert isinstance(journal.begin(request(CommandKind.START, generation=2)), Rejected)


def test_an_unsafe_directory_is_refused(tmp_path: Path) -> None:
    directory = tmp_path / "operations"
    directory.mkdir()
    os.chmod(directory, 0o755)

    with pytest.raises(StateError):
        CommandJournal(directory)
