"""
FastAPI dependencies: what the agent opened at startup, read from ``app.state``.
"""

import asyncio
from typing import Annotated

from fastapi import Depends
from libvirtpy.client import AsyncLibvirtClient
from starlette.requests import HTTPConnection

from virtbyte_agent.collectors.hypervisor import HypervisorIdentityCache
from virtbyte_agent.errors import ImagesNotAcceptedError, NotEnabledError
from virtbyte_agent.integrations.image_cache import ImageCache
from virtbyte_agent.integrations.ova_store import OvaStore
from virtbyte_agent.services.browser_media import BrowserMediaService
from virtbyte_agent.services.commands import CommandExecutor
from virtbyte_agent.services.console import ConsoleRelay
from virtbyte_agent.services.events import HypervisorEventHub
from virtbyte_agent.services.guest_device import GuestDeviceService
from virtbyte_agent.services.host_lifecycle import HostLifecycleService
from virtbyte_agent.services.networking import HostNetworkService
from virtbyte_agent.services.storage import HostStorageService
from virtbyte_contracts.agent import (
    CAPABILITY_CONSOLE_SERIAL,
    CAPABILITY_CONSOLE_SPICE,
    CAPABILITY_EVENTS,
    CAPABILITY_GUEST_AGENT,
    CAPABILITY_HOST_DEVICES,
    CAPABILITY_HOST_LIFECYCLE,
    CAPABILITY_NETWORK_ADMIN,
    CAPABILITY_STORAGE_ADMIN,
)
from virtbyte_contracts.browser_media import CAPABILITY_BROWSER_ISO, CAPABILITY_BROWSER_ISO_BOOT
from virtbyte_contracts.console import CAPABILITY_CONSOLE

__all__ = [
    "get_browser_media",
    "get_capabilities",
    "get_console",
    "get_event_hub",
    "get_executor",
    "get_guest_device",
    "get_host_lifecycle",
    "get_hypervisor_identity",
    "get_image_cache",
    "get_image_upload_lock",
    "get_libvirt",
    "get_network_admin",
    "get_observer",
    "get_ova_store",
    "get_storage_admin",
    "require_console",
    "require_executor",
    "require_guest_device",
    "require_host_lifecycle",
    "require_network_admin",
    "require_ova_store",
    "require_storage_admin",
]


def get_libvirt(connection: HTTPConnection) -> AsyncLibvirtClient:
    """
    Return the libvirt connection opened at startup.

    :param connection: the request or WebSocket being served.
    :return: The libvirt connection opened at startup.
    """
    client: AsyncLibvirtClient = connection.app.state.libvirt
    return client


def get_observer(connection: HTTPConnection) -> AsyncLibvirtClient:
    """
    Return the independent observation connection.

    :param connection: Active request or WebSocket.
    :return: Monitoring libvirt connection.
    """
    client: AsyncLibvirtClient = connection.app.state.observer
    return client


def get_hypervisor_identity(connection: HTTPConnection) -> HypervisorIdentityCache:
    """
    Return the cache of static monitoring metadata.

    :param connection: Active request or WebSocket.
    :return: Connection-scoped metadata cache.
    """
    cache: HypervisorIdentityCache = connection.app.state.hypervisor_identity
    return cache


def get_executor(connection: HTTPConnection) -> CommandExecutor | None:
    """
    Return the command executor, or ``None`` on an agent that only observes.

    :param connection: the request or WebSocket being served.
    :return: The command executor, or ``None`` on an agent that only observes.
    """
    executor: CommandExecutor | None = connection.app.state.executor
    return executor


def get_browser_media(connection: HTTPConnection) -> BrowserMediaService | None:
    """
    Return the optional browser media relay.

    :param connection: Agent request or WebSocket.
    """
    media: BrowserMediaService | None = getattr(connection.app.state, "browser_media", None)
    return media


def get_console(connection: HTTPConnection) -> ConsoleRelay | None:
    """
    Return the console relay, or ``None`` if consoles are not allowed.

    :param connection: the request or WebSocket being served.
    :return: The console relay, or ``None`` if consoles are not allowed.
    """
    console: ConsoleRelay | None = connection.app.state.console
    return console


def get_network_admin(connection: HTTPConnection) -> HostNetworkService | None:
    """
    Return the host network manager, or ``None`` if disabled.

    :param connection: the request being served.
    :return: The host network manager, or ``None`` if disabled.
    """
    service: HostNetworkService | None = getattr(connection.app.state, "network_admin", None)
    return service


def get_storage_admin(connection: HTTPConnection) -> HostStorageService | None:
    """
    Return the host storage pool manager, or ``None`` if disabled.

    :param connection: the request being served.
    :return: The host storage pool manager, or ``None`` if disabled.
    """
    service: HostStorageService | None = getattr(connection.app.state, "storage_admin", None)
    return service


def get_ova_store(connection: HTTPConnection) -> OvaStore | None:
    """
    Return the host OVA export archive store, or ``None`` if unavailable.

    :param connection: the request being served.
    :return: The host OVA export archive store, or ``None`` if unavailable.
    """
    store: OvaStore | None = getattr(connection.app.state, "ova_store", None)
    return store


def get_host_lifecycle(connection: HTTPConnection) -> HostLifecycleService | None:
    """
    Return the host maintenance & patch lifecycle manager, or ``None`` if disabled.

    :param connection: the request being served.
    :return: The host maintenance & patch lifecycle manager, or ``None`` if disabled.
    """
    service: HostLifecycleService | None = getattr(connection.app.state, "host_lifecycle", None)
    return service


def get_guest_device(connection: HTTPConnection) -> GuestDeviceService | None:
    """
    Return the guest-agent & host-device manager, or ``None`` if disabled.

    :param connection: the request being served.
    :return: The guest-agent & host-device manager, or ``None`` if disabled.
    """
    service: GuestDeviceService | None = getattr(connection.app.state, "guest_device", None)
    return service


def get_event_hub(connection: HTTPConnection) -> HypervisorEventHub:
    """
    Return the agent's live libvirt event hub.

    :param connection: the request being served.
    :return: The agent's live libvirt event hub.
    """
    hub: HypervisorEventHub = connection.app.state.events
    return hub


def get_image_upload_lock(connection: HTTPConnection) -> asyncio.Lock:
    """
    Return the lock that lets one image transfer run at a time, bounding disk and memory use.

    :param connection: the request being served.
    :return: The lock that lets one image transfer run at a time, bounding disk and memory use.
    """
    lock: asyncio.Lock = connection.app.state.image_upload
    return lock


def get_capabilities(
    executor: Annotated[CommandExecutor | None, Depends(get_executor)],
    console: Annotated[ConsoleRelay | None, Depends(get_console)],
    networking: Annotated[HostNetworkService | None, Depends(get_network_admin)],
    storage_admin: Annotated[HostStorageService | None, Depends(get_storage_admin)],
    host_lifecycle: Annotated[HostLifecycleService | None, Depends(get_host_lifecycle)],
    guest_device: Annotated[GuestDeviceService | None, Depends(get_guest_device)],
    events: Annotated[HypervisorEventHub, Depends(get_event_hub)],
    browser_media: Annotated[BrowserMediaService | None, Depends(get_browser_media)] = None,
) -> list[str]:
    """
    Return what this agent offers beyond observing.

    :param executor: the command executor, if guest actions are allowed.
    :param console: the console relay, if consoles are allowed.
    :param networking: the host network manager, if enabled.
    :param storage_admin: the host storage manager, if enabled.
    :param host_lifecycle: host maintenance evacuation & patching manager, if enabled.
    :param guest_device: guest-agent and host-device manager, if enabled.
    :param events: live libvirt event hub.
    :param browser_media: enabled transient optical media relay.
    :return: What this agent offers beyond observing.
    """
    capabilities = list(executor.capabilities) if executor else []
    if console is not None:
        capabilities.extend([CAPABILITY_CONSOLE, CAPABILITY_CONSOLE_SERIAL, CAPABILITY_CONSOLE_SPICE])
    if networking is not None:
        capabilities.append(CAPABILITY_NETWORK_ADMIN)

    if storage_admin is not None:
        capabilities.append(CAPABILITY_STORAGE_ADMIN)
    if host_lifecycle is not None:
        capabilities.append(CAPABILITY_HOST_LIFECYCLE)
    if guest_device is not None and guest_device.allow_guest_agent:
        capabilities.append(CAPABILITY_GUEST_AGENT)

    if guest_device is not None and guest_device.allow_host_devices:
        capabilities.append(CAPABILITY_HOST_DEVICES)
    if events.supported:
        capabilities.append(CAPABILITY_EVENTS)

    if browser_media is not None:
        capabilities.extend([CAPABILITY_BROWSER_ISO, CAPABILITY_BROWSER_ISO_BOOT])

    return capabilities


def require_executor(executor: Annotated[CommandExecutor | None, Depends(get_executor)]) -> CommandExecutor:
    """
    Return the command executor.

    :param executor: the command executor, if guest actions are allowed.
    :raises NotEnabledError: if this agent only observes.
    :return: The command executor.
    """
    if executor is None:
        raise NotEnabledError("guest actions")
    return executor


def require_console(console: Annotated[ConsoleRelay | None, Depends(get_console)]) -> ConsoleRelay:
    """
    Return the console relay.

    :param console: the console relay, if consoles are allowed.
    :raises NotEnabledError: if consoles are not allowed.
    :return: The console relay.
    """
    if console is None:
        raise NotEnabledError("consoles")
    return console


def get_image_cache(executor: Annotated[CommandExecutor | None, Depends(get_executor)]) -> ImageCache:
    """
    Return the image cache, which exists only where provisioning is enabled.

    :param executor: the command executor, if guest actions are allowed.
    :raises ImagesNotAcceptedError: if this agent does not provision.
    :return: The image cache, which exists only where provisioning is enabled.
    """
    if executor is None or executor.provisioner is None:
        raise ImagesNotAcceptedError("images are not accepted")
    return executor.provisioner.cache


def require_network_admin(
    networking: Annotated[HostNetworkService | None, Depends(get_network_admin)],
) -> HostNetworkService:
    """
    Return the host network manager.

    :param networking: optional host network manager.
    :raises NotEnabledError: if host network administration is disabled.
    :return: The host network manager.
    """
    if networking is None:
        raise NotEnabledError("host network administration")
    return networking


def require_storage_admin(
    storage_admin: Annotated[HostStorageService | None, Depends(get_storage_admin)],
) -> HostStorageService:
    """
    Return the host storage manager.

    :param storage_admin: optional host storage manager.
    :raises NotEnabledError: if host storage administration is disabled.
    :return: The host storage manager.
    """
    if storage_admin is None:
        raise NotEnabledError("host storage administration")
    return storage_admin


def require_ova_store(ova: Annotated[OvaStore | None, Depends(get_ova_store)]) -> OvaStore:
    """
    Return the agent's OVA archive store.

    :param ova: optional OVA store.
    :raises NotEnabledError: if OVA exports are not enabled.
    :return: The agent's OVA archive store.
    """
    if ova is None:
        raise NotEnabledError("OVA archive export")
    return ova


def require_host_lifecycle(
    lifecycle: Annotated[HostLifecycleService | None, Depends(get_host_lifecycle)],
) -> HostLifecycleService:
    """
    Return the host maintenance & patch lifecycle manager.

    :param lifecycle: optional host lifecycle manager.
    :raises NotEnabledError: if host lifecycle management is disabled.
    :return: The host maintenance & patch lifecycle manager.
    """
    if lifecycle is None:
        raise NotEnabledError("host lifecycle management")
    return lifecycle


def require_guest_device(
    service: Annotated[GuestDeviceService | None, Depends(get_guest_device)],
) -> GuestDeviceService:
    """
    Return the guest-agent and host-device service.

    :param service: optional guest/device service.
    :raises NotEnabledError: if guest-agent and host-device endpoints are disabled.
    :return: The guest-agent and host-device service.
    """
    if service is None:
        raise NotEnabledError("guest agent and host device operations")
    return service
