"""
The command executor, over libvirtpy's in-memory daemon.
"""

import asyncio
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from libvirtpy.client import AsyncLibvirtClient, DomainState
from libvirtpy.client.testing import AsyncFakeTransport
from libvirtpy.errors import LibvirtPyError
from libvirtpy.xml.domain import Domain

from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy, GuestHandlers
from virtbyte_contracts.browser_media import MediaGrant
from virtbyte_contracts.commands import CommandKind, CommandOutcome, CommandRequest, CommandResponse
from virtbyte_contracts.observation import VmRuntimeState

NODE, PROJECT, VM = uuid4(), uuid4(), uuid4()
DEFINITION = (
    "<domain type='kvm'><name>vm1</name><memory unit='MiB'>512</memory><vcpu>2</vcpu><os><type>hvm</type></os></domain>"
)


class Client(AsyncLibvirtClient):
    """
    The fake daemon, with switches to misbehave.
    """

    def __init__(self) -> None:
        super().__init__(AsyncFakeTransport())
        self.start_error: Exception | None = None
        self.ignore_shutdown = False
        self.forced_state: DomainState | None = None

    async def start_domain(self, domain: object, *, flags: int = 0) -> Domain:
        if self.start_error:
            raise self.start_error
        return await super().start_domain(domain, flags=flags)  # type: ignore[arg-type]

    async def shutdown_domain(self, domain: object, *, flags: int = 0) -> None:
        if not self.ignore_shutdown:
            await super().shutdown_domain(domain, flags=flags)  # type: ignore[arg-type]

    async def get_domain_state(self, domain: object) -> DomainState:
        if self.forced_state is not None:
            return self.forced_state
        return await super().get_domain_state(domain)  # type: ignore[arg-type]


@pytest.fixture
async def client() -> Client:
    fake = Client()
    await fake.define_domain(DEFINITION)
    return fake


@pytest.fixture
async def guest(client: Client) -> UUID:
    return UUID(str((await client.list_domains())[0].uuid))


@pytest.fixture
def executor(client: Client, tmp_path: Path) -> Iterator[CommandExecutor]:
    journal = CommandJournal(tmp_path / "operations")
    yield CommandExecutor(client, journal, CommandPolicy(NODE, shutdown_wait=0.05, poll=0.01))
    journal.close()


def command(
    kind: CommandKind,
    guest: UUID,
    generation: int,
    *,
    command_id: UUID | None = None,
    node: UUID = NODE,
    deadline: float = 600,
) -> CommandRequest:
    return CommandRequest(
        command_id=command_id or uuid4(),
        kind=kind,
        node_id=node,
        project_id=PROJECT,
        vm_id=VM,
        libvirt_uuid=guest,
        generation=generation,
        deadline_unix_ms=int((time.time() + deadline) * 1000),
    )


async def test_claim_start_and_shutdown_follow_the_power_state(executor: CommandExecutor, guest: UUID) -> None:
    claimed = await executor.execute(command(CommandKind.CLAIM, guest, 1))
    started = await executor.execute(command(CommandKind.START, guest, 2))
    stopped = await executor.execute(command(CommandKind.SHUTDOWN, guest, 3))

    assert claimed.outcome is CommandOutcome.SUCCEEDED
    assert claimed.observed_state is VmRuntimeState.STOPPED
    assert (started.outcome, started.observed_state) == (CommandOutcome.SUCCEEDED, VmRuntimeState.RUNNING)
    assert (stopped.outcome, stopped.observed_state) == (CommandOutcome.SUCCEEDED, VmRuntimeState.STOPPED)


async def test_the_desired_state_already_holding_is_a_success(executor: CommandExecutor, guest: UUID) -> None:
    await executor.execute(command(CommandKind.CLAIM, guest, 1))
    await executor.execute(command(CommandKind.START, guest, 2))

    again = await executor.execute(command(CommandKind.START, guest, 3))

    assert (again.outcome, again.stage) == (CommandOutcome.SUCCEEDED, "already-running")


async def test_a_finished_command_is_answered_from_the_journal(
    executor: CommandExecutor, client: Client, guest: UUID
) -> None:
    await executor.execute(command(CommandKind.CLAIM, guest, 1))
    start = command(CommandKind.START, guest, 2)
    first = await executor.execute(start)

    await client.shutdown_domain(guest)
    second = await executor.execute(start)

    assert second == first
    assert await client.get_domain_state(guest) == DomainState.SHUTOFF


async def test_a_missing_guest_is_refused_for_good(executor: CommandExecutor) -> None:
    response = await executor.execute(command(CommandKind.CLAIM, uuid4(), 1))

    assert (response.outcome, response.stage) == (CommandOutcome.FAILED, "missing")


async def test_libvirt_trouble_is_retryable_and_the_retry_still_runs(
    executor: CommandExecutor, client: Client, guest: UUID
) -> None:
    await executor.execute(command(CommandKind.CLAIM, guest, 1))
    start = command(CommandKind.START, guest, 2)
    client.start_error = LibvirtPyError("daemon went away")

    first = await executor.execute(start)
    client.start_error = None
    second = await executor.execute(start)

    assert first.outcome is CommandOutcome.RETRYABLE
    assert "daemon went away" in (first.message or "")
    assert second.outcome is CommandOutcome.SUCCEEDED


async def test_a_guest_that_ignores_shutdown_keeps_the_command_retryable(
    executor: CommandExecutor, client: Client, guest: UUID
) -> None:
    await executor.execute(command(CommandKind.CLAIM, guest, 1))
    await executor.execute(command(CommandKind.START, guest, 2))
    shutdown = command(CommandKind.SHUTDOWN, guest, 3)
    client.ignore_shutdown = True

    waiting = await executor.execute(shutdown)
    client.ignore_shutdown = False
    finished = await executor.execute(shutdown)

    assert (waiting.outcome, waiting.stage) == (CommandOutcome.RETRYABLE, "waiting-for-guest")
    assert finished.outcome is CommandOutcome.SUCCEEDED


@pytest.mark.parametrize("kind", [CommandKind.START, CommandKind.SHUTDOWN])
async def test_a_paused_guest_is_neither_resumed_nor_forced(
    executor: CommandExecutor, client: Client, guest: UUID, kind: CommandKind
) -> None:
    await executor.execute(command(CommandKind.CLAIM, guest, 1))
    client.forced_state = DomainState.PAUSED

    response = await executor.execute(command(kind, guest, 2))

    assert (response.outcome, response.stage) == (CommandOutcome.FAILED, "refused")


async def test_commands_for_another_node_or_past_their_deadline_do_nothing(
    executor: CommandExecutor, client: Client, guest: UUID
) -> None:
    await executor.execute(command(CommandKind.CLAIM, guest, 1))

    foreign = await executor.execute(command(CommandKind.START, guest, 2, node=uuid4()))
    late = await executor.execute(command(CommandKind.START, guest, 2, deadline=-1))

    assert (foreign.stage, late.stage) == ("refused", "expired")
    assert await client.get_domain_state(guest) == DomainState.SHUTOFF


async def test_a_journal_rejection_is_reported_as_a_refusal(executor: CommandExecutor, guest: UUID) -> None:
    response = await executor.execute(command(CommandKind.START, guest, 2))

    assert (response.outcome, response.stage) == (CommandOutcome.FAILED, "rejected")


async def test_unfinished_start_cannot_override_newer_shutdown(
    executor: CommandExecutor, client: Client, guest: UUID
) -> None:
    await executor.execute(command(CommandKind.CLAIM, guest, 1))
    start = command(CommandKind.START, guest, 2)
    client.start_error = OSError("lost connection")
    assert (await executor.execute(start)).outcome is CommandOutcome.RETRYABLE

    client.start_error = None
    assert (await executor.execute(command(CommandKind.SHUTDOWN, guest, 3))).outcome is CommandOutcome.SUCCEEDED
    assert (await executor.execute(start)).stage == "rejected"
    assert await client.get_domain_state(guest) == DomainState.SHUTOFF


async def test_expired_claim_leaves_guest_available(executor: CommandExecutor, guest: UUID) -> None:
    expired = command(CommandKind.CLAIM, guest, 1, deadline=-1)
    assert (await executor.execute(expired)).stage == "expired"
    fresh = command(CommandKind.CLAIM, guest, 1).model_copy(update={"vm_id": uuid4()})
    assert (await executor.execute(fresh)).outcome is CommandOutcome.SUCCEEDED


@pytest.mark.parametrize("kind", list(CommandKind))
async def test_dispatch_requires_the_correct_handler(kind: CommandKind, executor: CommandExecutor, guest: UUID) -> None:
    from unittest.mock import AsyncMock, MagicMock

    from virtbyte_agent.services.lifecycle import Lifecycle
    from virtbyte_agent.services.provisioner import Provisioner
    from virtbyte_contracts.commands import BACKUP_KINDS, SNAPSHOT_KINDS

    request = command(CommandKind.CLAIM, guest, 1).model_copy(update={"kind": kind})
    if kind in (
        CommandKind.CLAIM,
        CommandKind.START,
        CommandKind.SHUTDOWN,
        CommandKind.FORCE_STOP,
        CommandKind.REBOOT,
        CommandKind.FORCE_REBOOT,
    ):
        response = await executor._perform(request)
        assert (
            response.stage
            == {
                CommandKind.CLAIM: "claimed",
                CommandKind.START: "started",
                CommandKind.SHUTDOWN: "already-stopped",
                CommandKind.FORCE_STOP: "refused",
                CommandKind.REBOOT: "rebooted",
                CommandKind.FORCE_REBOOT: "refused",
            }[kind]
        )
        return

    assert (await executor._perform(request)).stage == "refused"
    management = MagicMock(spec=Lifecycle)
    provisioner = MagicMock(spec=Provisioner)
    enabled = CommandExecutor(
        AsyncMock(), executor.journal, CommandPolicy(NODE), GuestHandlers(provisioner=provisioner, lifecycle=management)
    )
    names = {
        CommandKind.DISK_MOVE: "move_disk",
        CommandKind.OVA_EXPORT: "export_ova",
        CommandKind.VM_CLONE: "clone_vm",
        CommandKind.DISK_RESIZE: "resize_disk",
        **dict.fromkeys(SNAPSHOT_KINDS, "snapshot"),
        **dict.fromkeys(BACKUP_KINDS, "backup"),
    }
    handler = getattr(provisioner if kind is CommandKind.PROVISION else management, names.get(kind, kind.value))
    handler.return_value = CommandResponse(
        command_id=request.command_id, outcome=CommandOutcome.FAILED, stage="test", message="refused"
    )
    assert await enabled._perform(request) is handler.return_value
    handler.assert_awaited_once_with(request)


async def test_browser_media_reservation_fences_concurrent_vm_commands(executor: CommandExecutor, guest: UUID) -> None:
    """
    Durable intent retries until the live browser medium has been released.
    """
    await executor.execute(command(CommandKind.CLAIM, guest, 1))
    await executor.execute(command(CommandKind.START, guest, 2))
    grant = MediaGrant(
        session_id=uuid4(),
        node_id=NODE,
        project_id=PROJECT,
        vm_id=VM,
        libvirt_uuid=guest,
        generation=2,
        size_bytes=4096,
        expires_unix_ms=int((time.time() + 60) * 1000),
    )
    assert await executor.reserve_browser_media(grant, 1) is None
    assert await executor.reserve_browser_media(grant, 1) is not None
    shutdown = command(CommandKind.SHUTDOWN, guest, 3)
    held = await executor.execute(shutdown)
    assert held.outcome is CommandOutcome.RETRYABLE
    assert held.stage == "browser-media"

    executor.release_browser_media(VM)
    stopped = await executor.execute(shutdown)
    assert stopped.outcome is CommandOutcome.SUCCEEDED
    assert stopped.observed_state is VmRuntimeState.STOPPED


async def test_browser_boot_invalid_configuration_is_terminal(
    executor: CommandExecutor, client: Client, guest: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Reject a confirmed incompatible staged boot configuration without repeatedly starting the guest.
    """
    from unittest.mock import AsyncMock

    from libvirtpy.rpc.errors import LibvirtError
    from libvirtpy.xml.domain.devices.devices import Devices

    from virtbyte_agent.domain.hardware import build_iso_device
    from virtbyte_agent.integrations.nbd_export import NbdEndpoint
    from virtbyte_agent.services.browser_media import LiveMedia, StagedBoot

    domain = await client.lookup_domain(guest)
    devices = Devices(disks=[build_iso_device(None)])
    domain = await client.define_domain(domain.model_copy(update={"devices": devices}))
    await executor.execute(command(CommandKind.CLAIM, guest, 1))
    grant = MediaGrant(
        session_id=uuid4(),
        node_id=NODE,
        project_id=PROJECT,
        vm_id=VM,
        libvirt_uuid=guest,
        generation=1,
        size_bytes=4096,
        expires_unix_ms=int((time.time() + 60) * 1000),
        staged=True,
    )
    assert await executor.reserve_browser_media(grant, 1) is None
    create = AsyncMock(side_effect=LibvirtError("unsupported boot configuration", code=67))
    monkeypatch.setattr(client, "create_domain", create)
    reader = asyncio.create_task(asyncio.sleep(60))
    media = LiveMedia.prepare(domain, guest, NbdEndpoint(12345, "browser-test"))
    boot = StagedBoot(grant, client, media, reader)
    executor.register_staged_media(boot)
    request = command(CommandKind.START, guest, 2).model_copy(update={"browser_media_session_id": grant.session_id})

    try:
        response = await executor.execute(request)
        assert response.outcome is CommandOutcome.FAILED
        assert response.stage == "browser-boot-config"
        assert response.message == "unsupported boot configuration"
        assert await client.get_domain_state(guest) is DomainState.SHUTOFF
        assert await executor.execute(request) == response
        create.assert_awaited_once()
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        await boot.close()
        executor.release_browser_media(VM)


async def test_async_commands_run_independently_and_replay(
    executor: CommandExecutor, client: Client, guest: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    second = await client.define_domain(DEFINITION.replace("vm1", "vm2"))
    second_guest = UUID(str(second.uuid))
    second_vm = uuid4()
    await executor.execute(command(CommandKind.CLAIM, guest, 1))
    await executor.execute(command(CommandKind.CLAIM, second_guest, 1).model_copy(update={"vm_id": second_vm}))
    original = client.start_domain
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocked(domain: object, *, flags: int = 0) -> Domain:
        if domain == guest:
            entered.set()
            await release.wait()

        return await original(domain, flags=flags)

    monkeypatch.setattr(client, "start_domain", blocked)
    first = command(CommandKind.START, guest, 2)
    other = command(CommandKind.START, second_guest, 2).model_copy(update={"vm_id": second_vm})
    try:
        accepted = await executor.submit(first)
        assert accepted.response is None
        await asyncio.wait_for(entered.wait(), 2)
        duplicate = await executor.submit(first)
        assert duplicate.state == "executing"
        conflict = await executor.submit(first.model_copy(update={"generation": 3}))
        assert conflict.response is not None
        assert conflict.response.outcome is CommandOutcome.FAILED
        busy = await executor.submit(command(CommandKind.SHUTDOWN, guest, 3))
        assert busy.response is not None and busy.response.stage == "agent-busy"
        assert (await asyncio.wait_for(executor.execute(other), 2)).outcome is CommandOutcome.SUCCEEDED
        pending = await executor.status(first.command_id, 0.01)
        assert pending is not None and pending.state == "executing"
    finally:
        release.set()

    finished = await executor.status(first.command_id, 2)
    assert finished is not None and finished.response is not None
    assert finished.response.outcome is CommandOutcome.SUCCEEDED
    assert (await executor.submit(first)).response == finished.response
    assert await executor.status(uuid4()) is None


async def test_reboot_resumes_the_start_phase_without_stopping_again(
    executor: CommandExecutor, client: Client, guest: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    await executor.execute(command(CommandKind.CLAIM, guest, 1))
    await executor.execute(command(CommandKind.START, guest, 2))
    shutdown = AsyncMock(wraps=client.shutdown_domain)
    monkeypatch.setattr(client, "shutdown_domain", shutdown)
    reboot = command(CommandKind.REBOOT, guest, 3)
    client.start_error = LibvirtPyError("start temporarily failed")
    first = await executor.execute(reboot)
    assert first.outcome is CommandOutcome.RETRYABLE
    assert executor.journal.restart_ready(reboot.command_id)
    assert await client.get_domain_state(guest) is DomainState.SHUTOFF

    client.start_error = None
    result = await executor.execute(reboot)
    assert result.outcome is CommandOutcome.SUCCEEDED and result.stage == "rebooted"
    assert await client.get_domain_state(guest) is DomainState.RUNNING
    assert await executor.execute(reboot) == result
    shutdown.assert_awaited_once()


async def test_force_reboot_respects_host_permission(executor: CommandExecutor, client: Client, guest: UUID) -> None:
    await executor.execute(command(CommandKind.CLAIM, guest, 1))
    await executor.execute(command(CommandKind.START, guest, 2))
    denied = await executor.execute(command(CommandKind.FORCE_REBOOT, guest, 3))
    assert denied.outcome is CommandOutcome.FAILED
    assert await client.get_domain_state(guest) is DomainState.RUNNING

    allowed = CommandExecutor(client, executor.journal, CommandPolicy(NODE, allow_force_stop=True))
    result = await allowed.execute(command(CommandKind.FORCE_REBOOT, guest, 4))
    assert result.outcome is CommandOutcome.SUCCEEDED and result.stage == "force-rebooted"
    assert await client.get_domain_state(guest) is DomainState.RUNNING
