"""
What the agent runs with: the libvirt connection, the command executor and the console relay.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI
from libvirtpy.client import AsyncLibvirtClient

from virtbyte_agent.collectors.hypervisor import HypervisorIdentityCache
from virtbyte_agent.integrations.backup_store import BackupStore
from virtbyte_agent.integrations.cloudinit import build_seed, find_xorriso
from virtbyte_agent.integrations.image_cache import ImageCache
from virtbyte_agent.integrations.ova_store import OvaStore
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.security.state import StateError, load_identity, prepare_private_directory
from virtbyte_agent.services.browser_media import BrowserMediaOptions, BrowserMediaService
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy, GuestHandlers
from virtbyte_agent.services.console import ConsoleOptions, ConsoleRelay
from virtbyte_agent.services.events import HypervisorEventHub
from virtbyte_agent.services.guest_device import GuestDeviceService
from virtbyte_agent.services.host_lifecycle import HostLifecycleService
from virtbyte_agent.services.lifecycle import Lifecycle, LifecyclePermissions, LifecyclePolicy, LifecycleStores
from virtbyte_agent.services.networking import HostNetworkService
from virtbyte_agent.services.provisioner import Provisioner, ProvisioningArtifacts, ProvisioningPolicy, SeedBuilder
from virtbyte_agent.services.storage import HostStorageService
from virtbyte_agent.settings import AgentSettings
from virtbyte_contracts.commands import CloudInitSpec

__all__ = [
    "AgentComponents",
    "ClientFactory",
    "ConsoleFactory",
    "ExecutorFactory",
    "GuestDeviceFactory",
    "HostLifecycleFactory",
    "NetworkFactory",
    "StorageFactory",
    "browser_media_factory",
    "console_factory",
    "executor_factory",
    "guest_device_factory",
    "host_lifecycle_factory",
    "network_factory",
    "ova_factory",
    "serving",
    "storage_factory",
]

type ClientFactory = Callable[[], Awaitable[AsyncLibvirtClient]]
type ExecutorFactory = Callable[[AsyncLibvirtClient], CommandExecutor]
type BrowserMediaFactory = Callable[[AsyncLibvirtClient, CommandExecutor], BrowserMediaService]
type ConsoleFactory = Callable[[AsyncLibvirtClient, CommandExecutor], ConsoleRelay]
type NetworkFactory = Callable[[AsyncLibvirtClient], HostNetworkService]
type StorageFactory = Callable[[AsyncLibvirtClient], HostStorageService]
type HostLifecycleFactory = Callable[[AsyncLibvirtClient], HostLifecycleService]
type GuestDeviceFactory = Callable[[AsyncLibvirtClient], GuestDeviceService]


@dataclass(frozen=True, slots=True)
class AgentComponents:
    """
    Optional components explicitly enabled for an agent application.
    """

    executor_factory: ExecutorFactory | None = None
    console_factory: ConsoleFactory | None = None
    browser_media_factory: BrowserMediaFactory | None = None
    network_factory: NetworkFactory | None = None
    storage_factory: StorageFactory | None = None
    ova_store: OvaStore | None = None
    host_lifecycle_factory: HostLifecycleFactory | None = None
    guest_device_factory: GuestDeviceFactory | None = None
    monitor_factory: ClientFactory | None = None


@asynccontextmanager
async def serving(app: FastAPI, client_factory: ClientFactory, components: AgentComponents) -> AsyncIterator[None]:
    """
    Open the libvirt connection and build agent components, closing them at shutdown.

    :param app: application being started.
    :param client_factory: opens the libvirt connection.
    :param components: explicitly configured optional factories and artifact store.
    :yields: None while the application resource scope is active.
    """
    client = await client_factory()
    try:
        monitor = await components.monitor_factory() if components.monitor_factory else client
    except BaseException:
        await client.close()
        raise

    executor = components.executor_factory(client) if components.executor_factory else None

    app.state.libvirt = client
    app.state.observer = monitor
    app.state.hypervisor_identity = HypervisorIdentityCache()
    app.state.executor = executor
    app.state.console = (
        components.console_factory(client, executor) if components.console_factory and executor else None
    )

    app.state.browser_media = (
        components.browser_media_factory(client, executor) if components.browser_media_factory and executor else None
    )

    app.state.network_admin = components.network_factory(client) if components.network_factory else None
    app.state.storage_admin = components.storage_factory(client) if components.storage_factory else None
    app.state.ova_store = components.ova_store

    app.state.host_lifecycle = components.host_lifecycle_factory(client) if components.host_lifecycle_factory else None
    app.state.guest_device = components.guest_device_factory(client) if components.guest_device_factory else None
    app.state.image_upload = asyncio.Lock()

    event_hub = HypervisorEventHub(monitor)
    app.state.events = event_hub
    await event_hub.start()
    if executor is not None:
        executor.bind_events(event_hub)

    try:
        yield
    finally:
        await event_hub.stop()
        if executor is not None:
            await executor.stop()
            executor.close()
        if monitor is not client:
            await monitor.close()

        await client.close()


def executor_factory(settings: AgentSettings) -> ExecutorFactory | None:
    """
    Build the factory of the command executor, if guest changes are allowed.

    :param settings: the agent configuration.
    :raises SystemExit: if the journal location or the node identity is unusable.
    :return: The factory of the command executor, if guest changes are allowed.
    """
    if not settings.allow_vm_actions:
        return None

    node_id = _node_id(settings)
    directory = _journal_directory(settings)
    try:
        prepare_private_directory(directory)
    except StateError as error:
        raise SystemExit(str(error)) from error

    def make(client: AsyncLibvirtClient) -> CommandExecutor:
        """
        Create the executor, and open its journal, at startup.

        :param client: the libvirt connection.
        """
        journal = CommandJournal(directory)
        provisioner = _provisioner(settings, client, directory, journal)
        return CommandExecutor(
            client,
            journal,
            CommandPolicy(
                node_id,
                allow_force_stop=settings.allow_force_stop,
                shutdown_wait=settings.shutdown_wait_seconds,
                concurrency=settings.command_concurrency,
                long_timeout=settings.long_command_timeout_seconds,
            ),
            GuestHandlers(provisioner=provisioner, lifecycle=_lifecycle(settings, client, provisioner, journal)),
        )

    return make


def browser_media_factory(settings: AgentSettings) -> BrowserMediaFactory | None:
    """
    Build the optional transient optical media service for this host.

    :param settings: Agent configuration.
    :raises SystemExit: If enabled without VM actions and online operations.
    """
    if not settings.allow_browser_iso:
        return None

    if not settings.allow_vm_actions or not settings.allow_online_ops:
        raise SystemExit("browser ISO requires VM actions and online operations")

    node_id = _node_id(settings)
    options = BrowserMediaOptions(
        settings.browser_iso_max_sessions,
        settings.browser_iso_chunk_kib << 10,
        settings.browser_iso_cache_mib << 20,
        settings.browser_iso_read_timeout_seconds,
        settings.browser_iso_idle_timeout_seconds,
    )

    def make(client: AsyncLibvirtClient, executor: CommandExecutor) -> BrowserMediaService:
        """
        Share the agent's libvirt connection and durable identity journal.

        :param client: Local libvirt connection.
        :param executor: VM binding journal owner.
        """
        return BrowserMediaService(client, executor, node_id, options)

    return make


def console_factory(settings: AgentSettings) -> ConsoleFactory | None:
    """
    Build the factory of the console relay, if the operator allowed consoles.

    Consoles need guest actions: the relay trusts only VMs the journal has bound.

    :param settings: the agent configuration.
    :raises SystemExit: if consoles are allowed without guest actions.
    :return: The factory of the console relay, if the operator allowed consoles.
    """
    if not settings.allow_console:
        return None
    if not settings.allow_vm_actions:
        raise SystemExit("consoles need VIRTBYTE_AGENT_ALLOW_VM_ACTIONS=true")

    node_id = _node_id(settings)

    def make(client: AsyncLibvirtClient, executor: CommandExecutor) -> ConsoleRelay:
        """
        Create the relay over the connection and journal opened at startup.

        :param client: the libvirt connection.
        :param executor: the command executor, whose journal the relay shares.
        """
        return ConsoleRelay(
            client,
            executor.journal,
            node_id,
            options=ConsoleOptions(
                fd_broker_dir=settings.console_fd_broker_dir, prefer_libvirt_fd=settings.console_prefer_libvirt_fd
            ),
        )

    return make


def network_factory(settings: AgentSettings) -> NetworkFactory | None:
    """
    Build the host network manager factory when network administration is opted in.

    :param settings: agent configuration.
    :return: The host network manager factory when network administration is opted in.
    """
    if not settings.allow_network_admin:
        return None
    return HostNetworkService


def storage_factory(settings: AgentSettings) -> StorageFactory | None:
    """
    Build the host storage pool manager factory when storage administration is opted in.

    :param settings: agent configuration.
    :return: The host storage pool manager factory when storage administration is opted in.
    """
    if not settings.allow_storage_admin:
        return None

    work_dir = None
    if settings.state_dir is not None or settings.operation_state_dir is not None:
        work_dir = _journal_directory(settings) / "storage-work"

    def make(client: AsyncLibvirtClient) -> HostStorageService:
        """
        Create the host storage manager bound to a connected libvirt client.

        :param client: writable libvirt client.
        """
        return HostStorageService(client, work_dir=work_dir)

    return make


def host_lifecycle_factory(settings: AgentSettings) -> HostLifecycleFactory | None:
    """
    Build the host evacuation and patch manager factory when host lifecycle is opted in.

    :param settings: agent configuration.
    :return: The host evacuation and patch manager factory when host lifecycle is opted in.
    """
    if not settings.allow_host_lifecycle and not settings.allow_live_migration:
        return None
    return HostLifecycleService


def guest_device_factory(settings: AgentSettings) -> GuestDeviceFactory | None:
    """
    Build the QEMU guest-agent, hostdev passthrough, and NIC security binding factory.

    :param settings: agent configuration.
    :return: The QEMU guest-agent, hostdev passthrough, and NIC security binding factory.
    """
    if not (settings.allow_guest_agent or settings.allow_host_devices or settings.allow_network_admin):
        return None

    def make(client: AsyncLibvirtClient) -> GuestDeviceService:
        """
        Create the guest/device service bound to a connected libvirt client.

        :param client: writable libvirt client.
        """
        return GuestDeviceService(
            client,
            allow_guest_agent=settings.allow_guest_agent,
            allow_host_devices=settings.allow_host_devices,
        )

    return make


def ova_factory(settings: AgentSettings) -> OvaStore | None:
    """
    Build the agent OVA archive store when storage administration or OVA dir is configured.

    :param settings: agent configuration.
    :return: The agent OVA archive store when storage administration or OVA dir is configured.
    """
    if not settings.allow_storage_admin and settings.ova_dir is None:
        return None
    root = settings.ova_dir if settings.ova_dir is not None else _journal_directory(settings) / "ova"
    return OvaStore(root)


def _lifecycle(
    settings: AgentSettings,
    client: AsyncLibvirtClient,
    provisioner: Provisioner | None,
    journal: CommandJournal,
) -> Lifecycle | None:
    """
    Build the configure, delete and cleanup handler for a provisioning agent.

    :param settings: the agent configuration.
    :param client: the libvirt connection.
    :param provisioner: the provisioner; the handler needs its approved pools.
    :param journal: shared command and retained-disk ledger.
    :return: The configure, delete and cleanup handler for a provisioning agent.
    """
    if provisioner is None:
        return None

    backup_store: BackupStore | None = None
    if settings.allow_backups:
        root = settings.backup_dir if settings.backup_dir is not None else _journal_directory(settings) / "backups"
        backup_store = BackupStore(root)

    return Lifecycle(
        client,
        LifecyclePolicy(
            frozenset(settings.approved_storage_pools),
            LifecyclePermissions(
                allow_delete=settings.allow_vm_deletion,
                allow_cleanup=settings.allow_retained_cleanup,
                allow_snapshots=settings.allow_snapshots,
                allow_online_ops=settings.allow_online_ops,
                allow_live_migration=settings.allow_live_migration,
                allow_fault_tolerance=settings.allow_fault_tolerance,
            ),
            networks=frozenset(settings.approved_networks),
        ),
        journal=journal,
        stores=LifecycleStores(
            backup_store=backup_store, ova_store=ova_factory(settings), image_cache=provisioner.cache
        ),
    )


def _provisioner(
    settings: AgentSettings,
    client: AsyncLibvirtClient,
    directory: Path,
    journal: CommandJournal,
) -> Provisioner | None:
    """
    Build the provisioner, if the operator opted in and approved resources.

    :param settings: the agent configuration.
    :param client: the libvirt connection.
    :param directory: the private operation directory; images are cached inside it.
    :param journal: shared command and retained-disk ledger.
    :raises SystemExit: if provisioning is enabled with nothing approved.
    :return: The provisioner, if the operator opted in and approved resources.
    """
    if not settings.allow_provisioning:
        return None
    if not settings.approved_storage_pools or not settings.approved_networks:
        raise SystemExit(
            "provisioning needs VIRTBYTE_AGENT_APPROVED_STORAGE_POOLS and VIRTBYTE_AGENT_APPROVED_NETWORKS"
        )
    return Provisioner(
        client,
        ProvisioningPolicy(
            frozenset(settings.approved_storage_pools),
            frozenset(settings.approved_networks),
            require_kvm=settings.require_kvm,
        ),
        ProvisioningArtifacts(ImageCache(directory / "images"), seed_builder=_seed_builder()),
        journal=journal,
    )


def _seed_builder() -> SeedBuilder | None:
    """
    Return the cloud-init media builder if xorriso is installed.

    :return: The cloud-init media builder if xorriso is installed.
    """
    xorriso = find_xorriso()
    if xorriso is None:
        return None

    async def build(vm_id: UUID, spec: CloudInitSpec) -> bytes:
        """
        Build the seed media for one VM.

        :param vm_id: the platform's VM identity.
        :param spec: the validated settings.
        :return: The seed media for one VM.
        """
        return await build_seed(xorriso, vm_id, spec)

    return build


def _node_id(settings: AgentSettings) -> UUID:
    """
    Return this agent's node identity.

    :param settings: the agent configuration.
    :raises SystemExit: if neither an enrollment nor ``VIRTBYTE_AGENT_NODE_ID`` says.
    :return: This agent's node identity.
    """
    if settings.state_dir is not None:
        identity = load_identity(settings.state_dir)
        if identity is not None:
            return UUID(identity.node_id)
    if settings.node_id is None:
        raise SystemExit("guest actions need an enrolled identity or VIRTBYTE_AGENT_NODE_ID")
    return settings.node_id


def _journal_directory(settings: AgentSettings) -> Path:
    """
    Return where the command journal lives.

    :param settings: the agent configuration.
    :raises SystemExit: if no durable private location is configured.
    :return: Where the command journal lives.
    """
    if settings.operation_state_dir is not None:
        return settings.operation_state_dir
    if settings.state_dir is None:
        raise SystemExit("guest actions need VIRTBYTE_AGENT_OPERATION_STATE_DIR")
    return settings.state_dir / "operations"
