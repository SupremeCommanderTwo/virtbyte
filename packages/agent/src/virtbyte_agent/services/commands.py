"""
Run lifecycle commands against libvirt, safely and repeatably.
"""

import asyncio
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Final, Protocol, assert_never
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.errors import LibvirtPyError
from libvirtpy.rpc.errors import NoDomainError

from virtbyte_agent.collectors.hypervisor import RUNTIME_STATES
from virtbyte_agent.repositories.journal import CommandJournal, Rejected, Replay
from virtbyte_agent.services.events import HypervisorEventHub
from virtbyte_agent.services.lifecycle import Lifecycle
from virtbyte_agent.services.provisioner import Provisioner
from virtbyte_agent.services.responses import done, failed, retryable
from virtbyte_contracts.agent import (
    CAPABILITY_ASYNC_COMMANDS,
    CAPABILITY_CLOUD_INIT,
    CAPABILITY_FORCE_STOP,
    CAPABILITY_IMAGES,
    CAPABILITY_PROVISIONING,
    CAPABILITY_REBOOT,
    CAPABILITY_VM_ACTIONS,
)
from virtbyte_contracts.browser_media import MediaGrant
from virtbyte_contracts.commands import (
    LONG_COMMAND_KINDS,
    CommandExecution,
    CommandKind,
    CommandOutcome,
    CommandRequest,
    CommandResponse,
)
from virtbyte_contracts.observation import VmRuntimeState

__all__ = ["CommandExecutor", "CommandPolicy", "GuestHandlers"]

LIBVIRT_TIMEOUT_SECONDS: Final[float] = 15.0
SHUTDOWN_WAIT_SECONDS: Final[float] = 2.5
POLL_SECONDS: Final[float] = 0.25
MAX_COMPLETED_EXECUTIONS: Final = 256
NO_STATUS_WAIT: Final = 0.0
INDEPENDENT_COMMANDS: Final = frozenset(
    {
        CommandKind.CLAIM,
        CommandKind.START,
        CommandKind.SHUTDOWN,
        CommandKind.FORCE_STOP,
        CommandKind.REBOOT,
        CommandKind.FORCE_REBOOT,
        CommandKind.HOT_PLUG_CPU_MEM,
    }
)
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CommandPolicy:
    """
    Host identity, power-operation permission and shutdown polling policy.
    """

    node_id: UUID
    shutdown_wait: float = SHUTDOWN_WAIT_SECONDS
    poll: float = POLL_SECONDS
    allow_force_stop: bool = False
    concurrency: int = 4
    long_timeout: float = 900.0


@dataclass(frozen=True, slots=True)
class GuestHandlers:
    """
    Optional guest provisioning and lifecycle command handlers.
    """

    provisioner: Provisioner | None = None
    lifecycle: Lifecycle | None = None


@dataclass(frozen=True, slots=True)
class _CommandJob:
    """
    Accepted command and its independent execution task.
    """

    request: CommandRequest
    task: asyncio.Task[CommandResponse]


class StagedBrowserMedia(Protocol):
    """
    Reserved media session capable of starting its guest while paused.
    """

    grant: MediaGrant

    async def boot(self, request: CommandRequest) -> CommandResponse:
        """
        Attach the staged disc and resume the guest.

        :param request: Authorized start command.
        """
        ...


class CommandExecutor:
    """
    Executes bounded independent VM commands and journals their decisions.
    """

    def __init__(
        self,
        client: AsyncLibvirtClient,
        journal: CommandJournal,
        policy: CommandPolicy,
        handlers: GuestHandlers = GuestHandlers(),
    ) -> None:
        """
        Create the executor.

        :param client: the libvirt connection, which needs write access.
        :param journal: the durable command record.
        :param policy: node identity and allowed power operation settings.
        :param handlers: enabled guest creation and lifecycle handlers.
        """
        self._client = client
        self._journal = journal
        self._node_id = policy.node_id

        self._shutdown_wait = policy.shutdown_wait
        self._poll = policy.poll

        self.provisioner = handlers.provisioner
        self._lifecycle = handlers.lifecycle

        if self.provisioner is not None:
            self.provisioner.bind_journal(journal)
        if self._lifecycle is not None:
            self._lifecycle.bind_journal(journal)
        self._allow_force_stop = policy.allow_force_stop

        self._admission_lock = asyncio.Lock()
        self._jobs: dict[UUID, _CommandJob] = {}

        self._active_vms: set[UUID] = set()
        self._executing: set[UUID] = set()
        self._completed: OrderedDict[UUID, CommandResponse] = OrderedDict()

        self._concurrency = policy.concurrency
        self._long_timeout = policy.long_timeout
        self._browser_media: set[UUID] = set()
        self._staged_media: dict[UUID, StagedBrowserMedia] = {}

        self._events: HypervisorEventHub | None = None

    @property
    def journal(self) -> CommandJournal:
        """
        The durable command record, shared with the console relay.
        """
        return self._journal

    @property
    def capabilities(self) -> list[str]:
        """
        What this agent tells the backend it may do.
        """
        capabilities = [CAPABILITY_VM_ACTIONS, CAPABILITY_ASYNC_COMMANDS, CAPABILITY_REBOOT]
        if self._allow_force_stop:
            capabilities.append(CAPABILITY_FORCE_STOP)
        if self._lifecycle is not None:
            capabilities += self._lifecycle.capabilities
        if self.provisioner is not None:
            capabilities += [CAPABILITY_PROVISIONING, CAPABILITY_IMAGES]
            if self.provisioner.seed_builder is not None:
                capabilities.append(CAPABILITY_CLOUD_INIT)
        return capabilities

    def bind_events(self, events: HypervisorEventHub) -> None:
        """
        Use the independent hypervisor event stream for power-state waits.

        :param events: Agent event hub.
        """
        self._events = events

    def close(self) -> None:
        """
        Close the journal; call once, when the agent stops.
        """
        self._journal.close()

    async def stop(self) -> None:
        """
        Cancel in-process executions before closing the command journal.
        """
        tasks = [job.task for job in self._jobs.values()]
        for task in tasks:
            task.cancel()

        await asyncio.gather(*tasks, return_exceptions=True)

    async def reserve_browser_media(self, grant: MediaGrant, limit: int) -> str | None:
        """
        Fence the VM against concurrent durable commands until transient media is ejected.

        :param grant: Backend-validated media identity and generation.
        :param limit: Host's configured concurrent media limit.
        :return: Safe rejection reason, or None when reserved.
        """
        async with self._admission_lock:
            reason = await asyncio.to_thread(self._journal.console_refusal, grant)
            if reason is not None:
                return reason

            if grant.vm_id in self._active_vms:
                return "a command is already executing for this VM"

            if grant.vm_id in self._browser_media or len(self._browser_media) >= limit:
                return "browser ISO already mounted or host session limit reached"

            self._browser_media.add(grant.vm_id)
            return None

    def register_staged_media(self, media: StagedBrowserMedia) -> None:
        """
        Register a prepared media session under its existing reservation.

        :param media: Staged media session.
        """
        self._staged_media[media.grant.vm_id] = media

    def release_browser_media(self, vm_id: UUID) -> None:
        """
        Release the reservation after live media cleanup.

        :param vm_id: Managed VM that owned the medium.
        """
        self._staged_media.pop(vm_id, None)
        self._browser_media.discard(vm_id)

    async def execute(self, request: CommandRequest) -> CommandResponse:
        """
        Run or join a journaled command through the synchronous compatibility endpoint.

        :param request: Command with immutable identity and content.
        :return: The command outcome.
        """
        job = await self._admit(request)
        if isinstance(job, CommandResponse):
            return job

        return await asyncio.shield(job.task)

    async def submit(self, request: CommandRequest) -> CommandExecution:
        """
        Persist a command and acknowledge it without waiting for libvirt.

        :param request: Command with immutable identity and content.
        :return: Current execution or final answer.
        """
        job = await self._admit(request)
        if isinstance(job, CommandResponse):
            return _finished(job)

        return self._progress(job)

    async def status(self, command_id: UUID, wait: float = NO_STATUS_WAIT) -> CommandExecution | None:
        """
        Read the command outcome, optionally waiting briefly for an active job.

        :param command_id: Previously submitted command identity.
        :param wait: Maximum wait for a running command.
        :return: Execution progress, final answer, or None when unknown.
        """
        job = self._jobs.get(command_id)
        if job is not None:
            if wait > 0:
                try:
                    response = await asyncio.wait_for(asyncio.shield(job.task), wait)
                except TimeoutError:
                    return self._progress(job)

                return _finished(response)

            return self._progress(job)

        recorded = self._completed.get(command_id) or await asyncio.to_thread(self._journal.result, command_id)
        return _finished(recorded) if recorded is not None else None

    async def _admit(self, request: CommandRequest) -> _CommandJob | CommandResponse:
        """
        Fence a command and reserve its affected VMs before creating an execution.

        :param request: Candidate command.
        :return: Accepted job, replayed result or refusal.
        """
        if request.node_id != self._node_id:
            return failed(request, "refused", "the command is for another node")

        async with self._admission_lock:
            job = self._jobs.get(request.command_id)
            if job is not None:
                if job.request != request:
                    return failed(request, "refused", "the command id was used with different content")

                return job

            return await self._reserve_job(request)

    async def _reserve_job(self, request: CommandRequest) -> _CommandJob | CommandResponse:
        """
        Persist the intent and reserve all affected resources under the admission lock.

        :param request: Validated candidate without an active duplicate.
        :return: New job, prior result or refusal.
        """
        affected = _affected_vms(request)
        if affected & self._active_vms or len(self._jobs) >= self._concurrency:
            return retryable(request, "agent-busy", "waiting for an agent execution slot")

        shared_busy = request.kind not in INDEPENDENT_COMMANDS and any(
            job.request.kind not in INDEPENDENT_COMMANDS for job in self._jobs.values()
        )
        if shared_busy:
            return retryable(request, "agent-busy", "waiting for shared storage or network resources")

        beginning = await asyncio.to_thread(self._journal.begin, request)
        if isinstance(beginning, Replay):
            return beginning.response

        if isinstance(beginning, Rejected):
            if beginning.stage == "expired-unconfirmed":
                return retryable(request, beginning.stage, beginning.reason)

            return failed(request, beginning.stage, beginning.reason)

        if affected & self._browser_media and request.browser_media_session_id is None:
            return retryable(request, "browser-media", "waiting for the browser ISO to be ejected")

        self._active_vms.update(affected)
        self._completed.pop(request.command_id, None)
        job = _CommandJob(request, asyncio.create_task(self._run_job(request)))
        self._jobs[request.command_id] = job
        return job

    def _progress(self, job: _CommandJob) -> CommandExecution:
        """
        Report whether an accepted command has entered its execution stage.

        :param job: Active command.
        :return: Current execution state.
        """
        state = "executing" if job.request.command_id in self._executing else "queued"
        return CommandExecution(command_id=job.request.command_id, state=state)

    async def _run_job(self, request: CommandRequest) -> CommandResponse:
        """
        Execute one accepted command, preserving shared storage and VM reservations.

        :param request: Journaled command.
        :return: Final attempt outcome.
        """
        try:
            response = await self._perform_job(request)

            if response.outcome is not CommandOutcome.RETRYABLE:
                await asyncio.to_thread(self._journal.finish, response)

        except Exception:
            LOGGER.exception("command execution failed for %s", request.command_id)
            response = retryable(request, "agent-error", "agent could not confirm the command outcome")
        finally:
            self._executing.discard(request.command_id)
            self._active_vms.difference_update(_affected_vms(request))
            self._jobs.pop(request.command_id, None)

        self._completed[request.command_id] = response
        if len(self._completed) > MAX_COMPLETED_EXECUTIONS:
            self._completed.popitem(last=False)

        return response

    async def _perform_job(self, request: CommandRequest) -> CommandResponse:
        """
        Begin execution only while the accepted intent remains within its deadline.

        :param request: Journaled command.
        :return: Attempt outcome.
        """
        if request.deadline_unix_ms <= time.time() * 1000:
            return retryable(request, "expired", "command deadline reached before execution")

        self._executing.add(request.command_id)
        return await self._act(request)

    async def _act(self, request: CommandRequest) -> CommandResponse:
        """
        Perform the command, turning libvirt trouble into a retryable answer.

        :param request: the accepted command.
        :return: The command outcome and any failure reason.
        """
        try:
            timeout = LIBVIRT_TIMEOUT_SECONDS + self._shutdown_wait
            if request.kind in LONG_COMMAND_KINDS:
                timeout = self._long_timeout

            remaining = max(0.0, request.deadline_unix_ms / 1000 - time.time())
            async with asyncio.timeout(min(timeout, remaining)):
                return await self._perform(request)
        except NoDomainError:
            return failed(request, "missing", "the guest does not exist on this node")
        except (LibvirtPyError, OSError, TimeoutError) as error:
            # Timing out or failing says nothing about whether libvirt acted.
            return retryable(request, "libvirt", f"{type(error).__name__}: {error}")

    async def _perform(self, request: CommandRequest) -> CommandResponse:
        """
        Dispatch on the kind of command.

        :param request: the accepted command.
        :return: The command outcome and any failure reason.
        """
        kind = request.kind
        if kind is CommandKind.PROVISION:
            if self.provisioner is None:
                return failed(request, "refused", "provisioning is not enabled")
            return await self.provisioner.provision(request)

        if kind is CommandKind.CLAIM:
            return done(request, "claimed", await self._state(request.libvirt_uuid))
        if kind is CommandKind.START:
            if request.browser_media_session_id is not None:
                return await self._boot_staged(request)

            return await self._start(request, await self._state(request.libvirt_uuid))
        if kind is CommandKind.SHUTDOWN:
            return await self._shutdown(request, await self._state(request.libvirt_uuid))
        if kind is CommandKind.FORCE_STOP:
            return await self._force_stop(request, await self._state(request.libvirt_uuid))
        if kind in (CommandKind.REBOOT, CommandKind.FORCE_REBOOT):
            return await self._restart(request)

        lifecycle = self._lifecycle
        if lifecycle is None:
            return failed(request, "refused", "VM management is not enabled")
        match kind:
            case CommandKind.CONFIGURE:
                return await lifecycle.configure(request)
            case CommandKind.DELETE:
                return await self._delete(lifecycle, request)
            case CommandKind.CLEANUP:
                return await lifecycle.cleanup(request)
            case CommandKind.BACKUP_CREATE | CommandKind.BACKUP_DELETE | CommandKind.BACKUP_RESTORE:
                return await lifecycle.backup(request)
            case CommandKind.SNAPSHOT_CREATE | CommandKind.SNAPSHOT_REVERT | CommandKind.SNAPSHOT_DELETE:
                return await lifecycle.snapshot(request)
            case CommandKind.DISK_MOVE:
                return await lifecycle.move_disk(request)
            case CommandKind.OVA_EXPORT:
                return await lifecycle.export_ova(request)
            case CommandKind.HOT_PLUG_CPU_MEM:
                return await lifecycle.hot_plug_cpu_mem(request)
            case CommandKind.HOT_PLUG_DEVICE:
                return await lifecycle.hot_plug_device(request)
            case CommandKind.DISK_RESIZE:
                return await lifecycle.resize_disk(request)
            case CommandKind.VM_CLONE:
                return await lifecycle.clone_vm(request)
            case CommandKind.LIVE_MIGRATE:
                return await lifecycle.live_migrate(request)
            case CommandKind.FT_CONFIGURE:
                return await lifecycle.ft_configure(request)
            case _:
                assert_never(kind)

    async def _delete(self, lifecycle: Lifecycle, request: CommandRequest) -> CommandResponse:
        """
        Record the tombstone only after successful guest deletion.

        :param lifecycle: enabled management handler.
        :param request: accepted delete request.
        :return: The command outcome and any failure reason.
        """
        response = await lifecycle.delete(request)
        if response.outcome is CommandOutcome.SUCCEEDED:
            await asyncio.to_thread(self._journal.mark_deleted, request.vm_id)
        return response

    async def _restart(self, request: CommandRequest) -> CommandResponse:
        """
        Stop and start one VM, persisting the phase boundary before starting.

        :param request: Journaled graceful or forced reboot.
        :return: Reboot outcome or a retryable intermediate result.
        """
        force = request.kind is CommandKind.FORCE_REBOOT
        if force and not self._allow_force_stop:
            return failed(request, "refused", "force reboot is not enabled on this host")

        if not await asyncio.to_thread(self._journal.restart_ready, request.command_id):
            state = await self._state(request.libvirt_uuid)
            stopped = await (self._force_stop(request, state) if force else self._shutdown(request, state))
            if stopped.outcome is not CommandOutcome.SUCCEEDED:
                return stopped

            await asyncio.to_thread(self._journal.mark_restart_ready, request.command_id)

        started = await self._start(request, await self._state(request.libvirt_uuid))
        if started.outcome is not CommandOutcome.SUCCEEDED:
            return started

        return done(request, "force-rebooted" if force else "rebooted", VmRuntimeState.RUNNING)

    async def _force_stop(self, request: CommandRequest, state: VmRuntimeState) -> CommandResponse:
        """
        Cut the power of a guest that did not shut down, if the host allows it.

        :param request: the force-stop command.
        :param state: the power state just read.
        :return: The command outcome and any failure reason.
        """
        if not self._allow_force_stop:
            return failed(request, "refused", "force-stop is not enabled on this host")
        if state is VmRuntimeState.STOPPED:
            return done(request, "already-stopped", state)

        await self._client.destroy_domain(request.libvirt_uuid)
        after = await self._wait_for_stop(request.libvirt_uuid)
        if after is VmRuntimeState.STOPPED:
            return done(request, "force-stopped", after)
        return retryable(request, "stopping", f"the guest is still {after}")

    async def _boot_staged(self, request: CommandRequest) -> CommandResponse:
        """
        Match the explicit start intent to its reserved session.

        :param request: Journaled start command.
        """
        media = self._staged_media.get(request.vm_id)
        if media is not None:
            grant = media.grant
            if (
                grant.session_id == request.browser_media_session_id
                and grant.generation + 1 == request.generation
                and grant.project_id == request.project_id
                and grant.libvirt_uuid == request.libvirt_uuid
            ):
                return await media.boot(request)

        if await self._state(request.libvirt_uuid) is VmRuntimeState.STOPPED:
            return failed(request, "browser-iso-disconnected", "Select the browser ISO again before starting the VM")

        return retryable(request, "browser-boot-unconfirmed", "The browser ISO session is no longer available")

    async def _start(self, request: CommandRequest, state: VmRuntimeState) -> CommandResponse:
        """
        Make the guest run, from whatever state a crashed attempt left it in.

        :param request: the start command.
        :param state: the power state just read.
        :return: The command outcome and any failure reason.
        """
        if state is VmRuntimeState.RUNNING:
            return done(request, "already-running", state)
        if state is not VmRuntimeState.STOPPED:
            return failed(request, "refused", f"cannot start a {state.value} guest")

        await self._client.start_domain(request.libvirt_uuid)
        after = await self._state(request.libvirt_uuid)
        if after is VmRuntimeState.RUNNING:
            return done(request, "started", after)
        return retryable(request, "starting", f"start requested; guest is {after}")

    async def _shutdown(self, request: CommandRequest, state: VmRuntimeState) -> CommandResponse:
        """
        Ask the guest to power off and wait a bounded time for it to do so.

        :param request: the shutdown command.
        :param state: the power state just read.
        :return: The command outcome and any failure reason.
        """
        if state is VmRuntimeState.STOPPED:
            return done(request, "already-stopped", state)
        if state not in (VmRuntimeState.RUNNING, VmRuntimeState.SHUTTING_DOWN):
            return failed(request, "refused", f"cannot shut down a {state.value} guest")

        if state is VmRuntimeState.RUNNING:
            await self._client.shutdown_domain(request.libvirt_uuid)
        after = await self._wait_for_stop(request.libvirt_uuid)
        if after is VmRuntimeState.STOPPED:
            return done(request, "stopped", after)
        return retryable(request, "waiting-for-guest", f"the guest has not powered off ({after})")

    async def _wait_for_stop(self, libvirt_uuid: UUID) -> VmRuntimeState:
        """
        Poll until the guest is off or the wait is over.

        :param libvirt_uuid: the guest.
        """
        deadline = time.monotonic() + self._shutdown_wait
        state = await self._state(libvirt_uuid)
        # layout-while: Poll the transitional guest state until stop or the monotonic deadline.
        while state is not VmRuntimeState.STOPPED and time.monotonic() < deadline:
            if self._events is not None and self._events.supported:
                await self._events.wait_for_domain_change(libvirt_uuid, min(1.0, max(0.0, deadline - time.monotonic())))
            else:
                await asyncio.sleep(self._poll)

            state = await self._state(libvirt_uuid)
        return state

    async def _state(self, libvirt_uuid: UUID) -> VmRuntimeState:
        """
        Read a guest's power state.

        :param libvirt_uuid: the guest.
        :raises NoDomainError: if libvirt has no such guest.
        :return: A guest's power state.
        """
        raw = await self._client.get_domain_state(libvirt_uuid)
        return RUNTIME_STATES.get(raw, VmRuntimeState.UNKNOWN)


def _affected_vms(request: CommandRequest) -> set[UUID]:
    """
    Identify VM identities that must be reserved together, including clone sources.

    :param request: Candidate command.
    :return: Affected managed VM identities.
    """
    affected = {request.vm_id}
    if request.vm_clone is not None:
        affected.add(request.vm_clone.source_vm_id)

    return affected


def _finished(response: CommandResponse) -> CommandExecution:
    """
    Wrap a completed attempt in the asynchronous execution contract.

    :param response: Command outcome.
    :return: Completed execution.
    """
    return CommandExecution(command_id=response.command_id, state="finished", response=response)
