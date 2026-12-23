"""
Transient read-only ISO media attached to the live guest only.
"""

import asyncio
import logging
import time
from collections import OrderedDict
from contextlib import suppress
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from fastapi import WebSocket
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.errors import LibvirtPyError
from libvirtpy.rpc.errors import ErrorNumber, LibvirtError
from libvirtpy.xml._types import PresenceFlag
from libvirtpy.xml.domain import Domain
from libvirtpy.xml.domain.devices.common import DeviceBoot
from libvirtpy.xml.domain.devices.devices import Devices
from libvirtpy.xml.domain.devices.disk import Disk, FileDisk, NetworkDisk
from libvirtpy.xml.domain.os import Boot
from libvirtpy.xml.domain.storage_source import NetworkHost, NetworkSource
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from virtbyte_agent.collectors.hypervisor import RUNTIME_STATES
from virtbyte_agent.domain.hardware import build_iso_device
from virtbyte_agent.domain.optical_media import AFFECT_LIVE, MODIFY_FORCE, has_scsi_controller, installation_drive
from virtbyte_agent.integrations.nbd_export import NbdEndpoint, NbdExport, serve_nbd
from virtbyte_agent.services.commands import CommandExecutor
from virtbyte_agent.services.guest_storage import find_domain
from virtbyte_agent.services.responses import done, failed, retryable
from virtbyte_contracts.browser_media import MediaGrant, MediaRange, MediaStatus
from virtbyte_contracts.commands import CommandRequest, CommandResponse
from virtbyte_contracts.console import ConsoleAnswer
from virtbyte_contracts.observation import VmRuntimeState

__all__ = ["BrowserMediaOptions", "BrowserMediaService", "LiveMedia", "MediaReader"]

_GRANT_TIMEOUT: Final = 10
_START_PAUSED: Final = 1
# virErrorNumber.VIR_ERR_CONFIG_UNSUPPORTED is not yet exposed by libvirtpy.
_CONFIG_UNSUPPORTED: Final = 67
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BrowserMediaOptions:
    """
    Local agent limits for media sessions, reading and caching.
    """

    max_sessions: int
    chunk_bytes: int
    cache_bytes: int
    read_timeout: float
    idle_timeout: float


class MediaReader:
    """
    Request one browser range at a time, optionally retaining recently read blocks.
    """

    def __init__(self, socket: WebSocket, options: BrowserMediaOptions) -> None:
        """
        Prepare a reader with an explicit one-frame window and bounded cache.

        :param socket: Agent/backend WebSocket.
        :param options: Read, timeout and cache limits.
        """
        self._socket = socket
        self._options = options

        self._lock = asyncio.Lock()
        self._pending: asyncio.Future[bytes] | None = None
        self._expected = 0
        self._closed = False

        self._cache: OrderedDict[tuple[int, int], bytes] = OrderedDict()
        self._cached_bytes = 0

    async def read(self, span: MediaRange) -> bytes:
        """
        Fetch a range or use its cached bytes, respecting the one-request window.

        :param span: Range inside the ISO.
        :raises ConnectionError: On disconnection or invalid response.
        :return: Exactly the requested bytes.
        """
        async with self._lock:
            if self._closed:
                raise ConnectionError("browser ISO disconnected")

            key = (span.offset, span.length)
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]

            block = await self._fetch(span)
            self._remember(key, block)
            return block

    async def receive(self) -> None:
        """
        Deliver one response only when a read is outstanding; watch for disconnection.
        """
        try:
            # layout-while: The browser supplies responses until disconnect or the idle deadline.
            while not self._closed:
                async with asyncio.timeout(self._options.idle_timeout):
                    frame = await self._socket.receive_bytes()

                self._accept(frame)
        except WebSocketDisconnect, TimeoutError, ValueError, KeyError:
            pass
        finally:
            self.close()

    def close(self) -> None:
        """
        Stop further reads and unblock any in-flight NBD request.
        """
        self._closed = True
        if self._pending is not None and not self._pending.done():
            self._pending.set_exception(ConnectionError("browser ISO disconnected"))

        self._cache.clear()
        self._cached_bytes = 0

    async def _fetch(self, span: MediaRange) -> bytes:
        """
        Send a fixed-size request and wait for an exactly matching response.

        :param span: Range to request from the browser.
        """
        self._pending = asyncio.get_running_loop().create_future()
        self._expected = span.length
        try:
            await self._socket.send_bytes(span.to_frame())
            return await asyncio.wait_for(self._pending, self._options.read_timeout)
        finally:
            if not self._pending.done():
                self._pending.cancel()

            self._pending = None

    def _accept(self, frame: bytes) -> None:
        """
        Reject unsolicited, oversized or truncated responses.

        :param frame: Binary browser response.
        :raises ValueError: If the response does not match an outstanding read.
        """
        if self._pending is None or self._pending.done() or len(frame) != self._expected:
            raise ValueError("unexpected browser ISO data")

        self._pending.set_result(frame)

    def _remember(self, key: tuple[int, int], block: bytes) -> None:
        """
        Evict oldest blocks before exceeding the configured cache size.

        :param key: Offset and length of the range.
        :param block: Validated bytes.
        """
        if len(block) > self._options.cache_bytes:
            return

        # layout-while: Every eviction decreases cached bytes until the new block fits.
        while self._cached_bytes + len(block) > self._options.cache_bytes:
            _, old = self._cache.popitem(last=False)
            self._cached_bytes -= len(old)

        self._cache[key] = block
        self._cached_bytes += len(block)


@dataclass(frozen=True, slots=True)
class LiveMedia:
    """
    A prepared live-only installation drive replacement and its previous empty drive.
    """

    vm: UUID
    replacement: NetworkDisk
    original: FileDisk | None

    @classmethod
    def prepare(cls, domain: Domain, vm: UUID, endpoint: NbdEndpoint) -> LiveMedia:
        """
        Use only Virtbyte's empty installation drive or hot-plug on an existing SCSI controller.

        :param domain: Live libvirt domain.
        :param vm: Domain UUID.
        :param endpoint: Locally generated private NBD endpoint.
        :raises ValueError: If there is no suitable empty drive.
        :return: The live-only media change and restoration descriptor.
        """
        drive = installation_drive(domain)
        if drive is not None and not _empty_drive(drive) and not _stale_browser_drive(drive):
            raise ValueError("eject the current installation ISO before mounting browser media")

        original = drive if isinstance(drive, FileDisk) else None
        if isinstance(drive, NetworkDisk):
            original = FileDisk.model_validate({**drive.model_dump(exclude={"type", "source"}), "type": "file"})

        if original is None and not has_scsi_controller(domain):
            raise ValueError("the VM needs an empty CD-ROM or SCSI controller")

        template = original or build_iso_device(None, bus="scsi")
        data = template.model_dump(exclude={"type", "source"})
        source = NetworkSource(
            protocol="nbd", name=endpoint.name, hosts=[NetworkHost(name="127.0.0.1", port=endpoint.port)]
        )
        replacement = NetworkDisk.model_validate(
            {**data, "type": "network", "source": source, "readonly": PresenceFlag()}
        )
        return cls(vm, replacement, original)

    def boot_definition(self, domain: Domain) -> Domain:
        """
        Prepare a one-run guest definition with the browser disc first in the boot order.

        :param domain: Persistent stopped guest definition.
        :return: Temporary typed configuration for libvirt's create operation.
        """
        if domain.os is None or domain.devices is None or self.original is None:
            raise ValueError("browser ISO boot requires a configured guest with an empty CD-ROM")

        current = installation_drive(domain)
        if current != self.original:
            raise ValueError("the installation drive changed after browser ISO selection")

        devices = domain.devices
        bootable = (*devices.disks, *devices.interfaces, *devices.hostdevs, *devices.filesystems, *devices.redirdevs)
        if any(device.boot is not None for device in bootable):
            devices = _device_boot_order(devices, self.replacement)
            os = domain.os.model_copy(update={"boots": []})
            return domain.model_copy(update={"devices": devices, "os": os})

        boot_order = domain.os.boots or [Boot(dev="hd")]
        boots = [Boot(dev="cdrom"), *(boot for boot in boot_order if boot.dev != "cdrom")]

        disks = [self.replacement if disk == current else disk for disk in devices.disks]
        devices = devices.model_copy(update={"disks": disks})
        os = domain.os.model_copy(update={"boots": boots})
        return domain.model_copy(update={"devices": devices, "os": os})

    async def mount(self, client: AsyncLibvirtClient) -> None:
        """
        Attach the network-backed optical medium without updating persistent XML.

        :param client: Local libvirt connection.
        """
        if self.original is None:
            await client.attach_domain_device(self.vm, self.replacement, flags=AFFECT_LIVE)
            return

        await client.update_domain_device(self.vm, self.replacement, flags=AFFECT_LIVE | MODIFY_FORCE)

    async def eject(self, client: AsyncLibvirtClient) -> None:
        """
        Restore only this session's drive, preserving any later user changes.

        :param client: Local libvirt connection.
        """
        domain = await find_domain(client, self.vm)
        if domain is None:
            return

        drive = installation_drive(domain)
        if not isinstance(drive, NetworkDisk) or not _same_source(drive, self.replacement):
            return

        if self.original is not None:
            empty = self.original.model_copy(update={"boot": drive.boot})
            await client.update_domain_device(self.vm, empty, flags=AFFECT_LIVE | MODIFY_FORCE)
            return

        await client.detach_domain_device(self.vm, self.replacement, flags=AFFECT_LIVE)


class StagedBoot:
    """
    Keep a stopped guest untouched until its explicitly associated start command.
    """

    def __init__(
        self, grant: MediaGrant, client: AsyncLibvirtClient, media: LiveMedia, receive: asyncio.Task[None]
    ) -> None:
        """
        Retain the prepared optical drive and private export.

        :param grant: Authorized staged session.
        :param client: Local libvirt connection.
        :param media: Prepared drive change.
        :param receive: Browser connection reader.
        """
        self.grant = grant
        self._client = client
        self._media = media
        self._receive = receive

        self._lock = asyncio.Lock()
        self.booted = asyncio.Event()

        self._closed = False
        self._started = False
        self._mounted = False
        self._resume_requested = False

    async def boot(self, request: CommandRequest) -> CommandResponse:
        """
        Start paused, attach before firmware executes, then resume.

        :param request: Authorized durable start command.
        """
        async with self._lock:
            return await self._boot(request)

    async def close(self) -> None:
        """
        Release the live drive and roll back an unresumed start.
        """
        self._closed = True
        async with self._lock:
            await self._rollback()
            if self._mounted:
                await self._media.eject(self._client)

    async def _boot(self, request: CommandRequest) -> CommandResponse:
        """
        Execute or resume a single session's staged start.

        :param request: Authorized durable start command.
        """
        state = await self._state()
        if self._resume_requested and state is VmRuntimeState.RUNNING:
            self.booted.set()
            return done(request, "browser-iso-booted", state)

        if self._disconnected():
            if self._resume_requested:
                return retryable(
                    request, "browser-boot-unconfirmed", "Browser ISO disconnected after resume was requested"
                )

            return failed(request, "browser-iso-disconnected", "Select the browser ISO again before starting the VM")

        if self._resume_requested and state is VmRuntimeState.STOPPED:
            return failed(request, "browser-boot-stopped", "The guest stopped after boot was requested")

        if state is not VmRuntimeState.STOPPED and not (self._started and state is VmRuntimeState.PAUSED):
            return failed(request, "refused", "Browser ISO boot requires a stopped VM")

        definition = None
        if state is VmRuntimeState.STOPPED:
            domain = await self._client.lookup_domain(self.grant.libvirt_uuid)
            try:
                definition = self._media.boot_definition(domain)
            except ValueError as error:
                return failed(request, "browser-iso-refused", str(error))

        try:
            if definition is not None:
                refusal = await self._launch_paused(request, definition)
                if refusal is not None:
                    return refusal

            if await self._state() is not VmRuntimeState.PAUSED:
                return retryable(request, "browser-boot-unconfirmed", "Could not confirm paused start")

            if not self._mounted:
                return retryable(request, "browser-boot-unconfirmed", "Could not confirm boot media attachment")

            if self._disconnected():
                return failed(request, "browser-iso-disconnected", "Browser ISO disconnected before boot")

            self._resume_requested = True
            await self._client.resume_domain(self.grant.libvirt_uuid)
        finally:
            await self._rollback()

        after = await self._state()
        if after is VmRuntimeState.RUNNING:
            self.booted.set()
            return done(request, "browser-iso-booted", after)

        return retryable(request, "starting", f"Browser ISO attached; guest is {after}")

    async def _launch_paused(self, request: CommandRequest, definition: Domain) -> CommandResponse | None:
        """
        Launch the configured guest or report a definitive invalid configuration.

        :param request: Authorized durable start command.
        :param definition: Temporary boot configuration.
        :return: Permanent refusal or None when launched.
        """
        self._started = True
        try:
            await self._client.create_domain(definition, flags=_START_PAUSED)
        except LibvirtError as error:
            invalid = error.code in (_CONFIG_UNSUPPORTED, ErrorNumber.XML_ERROR, ErrorNumber.INVALID_ARG)
            if invalid and await self._state() is VmRuntimeState.STOPPED:
                return failed(request, "browser-boot-config", str(error))

            raise

        self._mounted = True
        return None

    def _disconnected(self) -> bool:
        """
        Check transport lifetime before starting or resuming the guest.
        """
        return self._closed or self._receive.done() or time.time() * 1000 >= self.grant.expires_unix_ms

    async def _state(self) -> VmRuntimeState | None:
        """
        Read the actual hypervisor power state.
        """
        return RUNTIME_STATES.get(await self._client.get_domain_state(self.grant.libvirt_uuid))

    async def _rollback(self) -> None:
        """
        Stop only a paused guest started by this session before any resume was requested.
        """
        if not self._started or self._resume_requested:
            return

        if await self._state() is VmRuntimeState.PAUSED:
            await self._client.destroy_domain(self.grant.libvirt_uuid)

        self._started = False
        self._mounted = False


class BrowserMediaService:
    """
    Admit one transient browser-backed installation disc per VM.
    """

    def __init__(
        self, client: AsyncLibvirtClient, executor: CommandExecutor, node_id: UUID, options: BrowserMediaOptions
    ) -> None:
        """
        Construct the node-local media service.

        :param client: Local libvirt connection.
        :param executor: Authoritative VM bindings and durable command fence.
        :param node_id: This agent's identity.
        :param options: Media resource limits.
        """
        self._client = client
        self._executor = executor
        self._node_id = node_id
        self._options = options

    async def serve(self, socket: WebSocket) -> None:
        """
        Accept a pinned-backend grant and run the live medium session.

        :param socket: Backend-only mutual TLS connection.
        """
        await socket.accept()
        grant = await _read_grant(socket)
        if grant is None:
            await _refuse(socket, "invalid media grant")
            return

        reason = await self._refusal(grant)
        if reason is not None:
            await _refuse(socket, reason)
            return

        try:
            await self._run(socket, grant)
        finally:
            self._executor.release_browser_media(grant.vm_id)

    async def _refusal(self, grant: MediaGrant) -> str | None:
        """
        Check node, grant expiry, journal identity and local capacity.

        :param grant: Backend grant.
        :return: Refusal reason or None.
        """
        if grant.node_id != self._node_id or grant.expires_unix_ms <= time.time() * 1000:
            return "expired or wrong-node media grant"

        return await self._executor.reserve_browser_media(grant, self._options.max_sessions)

    async def _run(self, socket: WebSocket, grant: MediaGrant) -> None:
        """
        Open the private read-only NBD export and always eject its live drive on disconnect.

        :param socket: Agent/backend WebSocket.
        :param grant: Authorized media grant.
        """
        reader = MediaReader(socket, self._options)
        await socket.send_text(ConsoleAnswer(ok=True).model_dump_json())
        receive = asyncio.create_task(reader.receive())
        try:
            export = NbdExport(grant.size_bytes, self._options.chunk_bytes, reader.read)
            async with serve_nbd(export) as endpoint:
                await self._mount_session(socket, grant, endpoint, receive)
        except LibvirtPyError:
            logger.warning("libvirt refused browser ISO for VM %s", grant.libvirt_uuid)
            await _send_error(socket, "libvirt refused browser ISO attachment or ejection")
        except (ValueError, OSError, TimeoutError) as error:
            await _send_error(socket, str(error))
        finally:
            reader.close()
            receive.cancel()
            await asyncio.gather(receive, return_exceptions=True)
            with suppress(RuntimeError, WebSocketDisconnect):
                await socket.close()

    async def _mount_session(
        self, socket: WebSocket, grant: MediaGrant, endpoint: NbdEndpoint, receive: asyncio.Task[None]
    ) -> None:
        """
        Validate the live guest, mount media, wait for the connection and release it.

        :param socket: Active backend transport.
        :param grant: Authorized media grant.
        :param endpoint: Private local export.
        :param receive: Task consuming browser responses.
        """
        domain = await self._client.lookup_domain(grant.libvirt_uuid)
        state = RUNTIME_STATES.get(await self._client.get_domain_state(domain))
        if grant.staged:
            if state is not VmRuntimeState.STOPPED:
                raise ValueError("browser ISO boot requires a stopped VM")

            await self._stage(socket, grant, LiveMedia.prepare(domain, grant.libvirt_uuid, endpoint), receive)
            return

        if state not in (VmRuntimeState.RUNNING, VmRuntimeState.PAUSED):
            raise ValueError("browser ISO requires a running or paused VM")

        media = LiveMedia.prepare(domain, grant.libvirt_uuid, endpoint)
        try:
            await media.mount(self._client)
            await socket.send_text(MediaStatus(state="mounted").model_dump_json())
            remaining = max(0.0, grant.expires_unix_ms / 1000 - time.time())
            await asyncio.wait_for(receive, remaining)
        finally:
            await self._eject(media)

    async def _stage(self, socket: WebSocket, grant: MediaGrant, media: LiveMedia, receive: asyncio.Task[None]) -> None:
        """
        Keep the private export available until explicit start or disconnect.

        :param socket: Active backend transport.
        :param grant: Authorized staged session.
        :param media: Prepared optical drive.
        :param receive: Browser connection reader.
        """
        boot = StagedBoot(grant, self._client, media, receive)
        if media.original is None:
            raise ValueError("browser ISO boot requires a stopped VM with an empty CD-ROM")

        self._executor.register_staged_media(boot)
        ready = asyncio.create_task(boot.booted.wait())
        try:
            await socket.send_text(MediaStatus(state="staged", session_id=grant.session_id).model_dump_json())
            remaining = max(0.0, grant.expires_unix_ms / 1000 - time.time())
            async with asyncio.timeout(remaining):
                await asyncio.wait((ready, receive), return_when=asyncio.FIRST_COMPLETED)
                if ready.done() and not receive.done():
                    await socket.send_text(MediaStatus(state="mounted").model_dump_json())
                    await receive
        finally:
            ready.cancel()
            await asyncio.gather(ready, return_exceptions=True)
            await boot.close()

    async def _eject(self, media: LiveMedia) -> None:
        """
        Attempt restoration and record a failure explicitly for the host operator.

        :param media: Session-specific live drive.
        """
        try:
            await media.eject(self._client)
        except LibvirtPyError:
            logger.exception("failed to eject browser media for VM %s", media.vm)


def _device_boot_order(devices: Devices, replacement: NetworkDisk) -> Devices:
    """
    Put the installation disc first without mixing device and OS boot priorities.

    :param devices: Persistent guest devices.
    :param replacement: Read-only browser installation drive.
    :return: A temporary device list retaining the relative priority of existing boot devices.
    """
    if replacement.boot is not None and replacement.boot.order == 1:
        disks = [replacement if disk.target == replacement.target else disk for disk in devices.disks]
        return devices.model_copy(update={"disks": disks})

    boot = replacement.boot or DeviceBoot(order=1)
    first = replacement.model_copy(update={"boot": boot.model_copy(update={"order": 1})})
    disks = [
        first if disk.target == replacement.target else disk.model_copy(update={"boot": _shift_boot(disk.boot)})
        for disk in devices.disks
    ]
    return devices.model_copy(
        update={
            "disks": disks,
            "interfaces": [
                device.model_copy(update={"boot": _shift_boot(device.boot)}) for device in devices.interfaces
            ],
            "hostdevs": [device.model_copy(update={"boot": _shift_boot(device.boot)}) for device in devices.hostdevs],
            "filesystems": [
                device.model_copy(update={"boot": _shift_boot(device.boot)}) for device in devices.filesystems
            ],
            "redirdevs": [device.model_copy(update={"boot": _shift_boot(device.boot)}) for device in devices.redirdevs],
        }
    )


def _shift_boot(boot: DeviceBoot | None) -> DeviceBoot | None:
    """
    Make room for the installation drive at first priority.

    :param boot: Existing device boot priority.
    :return: The original priority shifted by one, if present.
    """
    if boot is None:
        return None

    return boot.model_copy(update={"order": boot.order + 1})


def _same_source(actual: NetworkDisk, expected: NetworkDisk) -> bool:
    """
    Compare the generated export identity even when libvirt normalizes other fields.

    :param actual: Current live network drive.
    :param expected: Session's generated disk.
    """
    left, right = actual.source, expected.source
    if left is None or right is None or left.protocol != right.protocol or left.name != right.name:
        return False

    return [(host.name, host.port) for host in left.hosts] == [(host.name, host.port) for host in right.hosts]


def _stale_browser_drive(drive: Disk) -> bool:
    """
    Recognize a transient loopback export left by an interrupted local agent.

    :param drive: Installation device from the live definition.
    """
    if not isinstance(drive, NetworkDisk) or drive.device != "cdrom" or drive.readonly is None:
        return False

    source = drive.source
    if source is None or source.protocol != "nbd" or not source.name or len(source.hosts) != 1:
        return False

    return source.name.startswith("virtbyte-browser-") and source.hosts[0].name == "127.0.0.1"


def _empty_drive(drive: Disk) -> bool:
    """
    Test whether a drive is an empty file-backed CD-ROM.

    :param drive: Installation device.
    """
    return isinstance(drive, FileDisk) and drive.device == "cdrom" and (drive.source is None or not drive.source.file)


async def _read_grant(socket: WebSocket) -> MediaGrant | None:
    """
    Read one short grant before starting any local listener or media operation.

    :param socket: Backend connection.
    """
    try:
        async with asyncio.timeout(_GRANT_TIMEOUT):
            return MediaGrant.model_validate_json(await socket.receive_text())
    except ValidationError, WebSocketDisconnect, TimeoutError, KeyError:
        return None


async def _refuse(socket: WebSocket, reason: str) -> None:
    """
    Reject an invalid grant and close the connection.

    :param socket: Backend connection.
    :param reason: Safe refusal reason.
    """
    with suppress(RuntimeError, WebSocketDisconnect):
        await socket.send_text(ConsoleAnswer(ok=False, error=reason[:256]).model_dump_json())
        await socket.close(code=1008)


async def _send_error(socket: WebSocket, reason: str) -> None:
    """
    Report a failed session while the backend still listens.

    :param socket: Backend connection.
    :param reason: Short failure description.
    """
    with suppress(RuntimeError, WebSocketDisconnect):
        await socket.send_text(MediaStatus(state="error", detail=reason[:256]).model_dump_json())
