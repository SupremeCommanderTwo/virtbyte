"""
Dependency providers for compute, provisioning, storage, networking, console, image, and resilience services.
"""

import uuid
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.db import Database
from virtbyte_backend.dependencies.session import get_db_session
from virtbyte_backend.dependencies.state import (
    get_agent_client,
    get_backend_id,
    get_clock,
    get_database,
    get_image_store,
    get_policy,
    get_settings,
)
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.console_access import ConsoleWorker
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.integrations.agent import AgentClient
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.backups import BackupService
from virtbyte_backend.services.compute import ComputeService
from virtbyte_backend.services.console import ConsoleService
from virtbyte_backend.services.console_relay import ConsoleRelay
from virtbyte_backend.services.images import ImageService
from virtbyte_backend.services.libraries import LibraryService
from virtbyte_backend.services.management import ManagementService
from virtbyte_backend.services.networking import NetworkingService
from virtbyte_backend.services.online_ops import OnlineOpsService
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_backend.services.provisioning.placement import PlacementPolicy
from virtbyte_backend.services.reconciliation import ReconciliationService
from virtbyte_backend.services.resilience import ResilienceService
from virtbyte_backend.services.snapshots import SnapshotService
from virtbyte_backend.services.storage_ops import DatastoreClusterService, DiskControlService, StorageOpsService
from virtbyte_backend.services.storage_ops.port import StorageRuntime
from virtbyte_backend.services.templates import TemplateService
from virtbyte_backend.services.vds import VdsService
from virtbyte_backend.settings import BackendSettings

__all__ = [
    "get_admission",
    "get_backup_service",
    "get_compute_service",
    "get_console_relay",
    "get_console_service",
    "get_datastore_cluster_service",
    "get_disk_control_service",
    "get_image_service",
    "get_library_service",
    "get_management_service",
    "get_networking_service",
    "get_online_ops_service",
    "get_provisioning_service",
    "get_reconciliation_service",
    "get_resilience_service",
    "get_snapshot_service",
    "get_storage_ops_service",
    "get_template_service",
    "get_vds_service",
]


def get_admission(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    policy: Annotated[FreshnessPolicy, Depends(get_policy)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> Admission:
    """
    Build the helpers every task-creating service shares.

    :param session: the request's database session.
    :param policy: the freshness thresholds.
    :param clock: the source of the current time.
    """
    return Admission(session, policy, clock)


def get_compute_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admission: Annotated[Admission, Depends(get_admission)],
    policy: Annotated[FreshnessPolicy, Depends(get_policy)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> ComputeService:
    """
    Build the compute service.

    :param session: the request's database session.
    :param admission: the locks, readiness checks and task records every use case shares.
    :param policy: the freshness thresholds.
    :param clock: the source of the current time.
    """
    return ComputeService(session, admission, policy, clock)


def get_provisioning_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admission: Annotated[Admission, Depends(get_admission)],
    policy: Annotated[FreshnessPolicy, Depends(get_policy)],
    clock: Annotated[Clock, Depends(get_clock)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> ProvisioningService:
    """
    Build the provisioning service.

    :param session: the request's database session.
    :param admission: project locks, quotas, idempotency and task records.
    :param policy: the freshness thresholds.
    :param clock: the source of the current time.
    :param settings: whether placement requires KVM.
    """
    return ProvisioningService(session, admission, PlacementPolicy(policy, settings.provision_requires_kvm), clock)


def get_management_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admission: Annotated[Admission, Depends(get_admission)],
    compute: Annotated[ComputeService, Depends(get_compute_service)],
    provisioning: Annotated[ProvisioningService, Depends(get_provisioning_service)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> ManagementService:
    """
    Build the management service.

    :param session: the request's database session.
    :param admission: node readiness and the shared admission steps.
    :param compute: reads a VM back as the API shows it.
    :param provisioning: capacity facts about nodes.
    :param clock: the source of the current time.
    """
    return ManagementService(session, admission, compute, provisioning, clock)


def get_reconciliation_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admission: Annotated[Admission, Depends(get_admission)],
    management: Annotated[ManagementService, Depends(get_management_service)],
    policy: Annotated[FreshnessPolicy, Depends(get_policy)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> ReconciliationService:
    """
    Build the VM reconciliation service.

    :param session: the request's database session.
    :param admission: locking and task queueing helpers.
    :param management: disk layout helper.
    :param policy: node freshness thresholds.
    :param clock: the source of the current time.
    """
    return ReconciliationService(session, admission, management, policy, clock)


def get_snapshot_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admission: Annotated[Admission, Depends(get_admission)],
    management: Annotated[ManagementService, Depends(get_management_service)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> SnapshotService:
    """
    Build the snapshot service.

    :param session: the request's database session.
    :param admission: node readiness checks.
    :param management: shared admission helpers and capacity checks.
    :param clock: the source of the current time.
    """
    return SnapshotService(session, admission, management, clock)


def get_backup_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admission: Annotated[Admission, Depends(get_admission)],
    management: Annotated[ManagementService, Depends(get_management_service)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> BackupService:
    """
    Build the VM backup and schedule service.

    :param session: request database session.
    :param admission: VM locking, node readiness and task queueing helpers.
    :param management: stopped-guest verification.
    :param clock: source of current UTC time.
    """
    return BackupService(session, admission, management, clock)


def get_networking_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admission: Annotated[Admission, Depends(get_admission)],
    agents: Annotated[AgentClient | None, Depends(get_agent_client)],
) -> NetworkingService:
    """
    Build the host virtual networking, IPAM and security group service.

    :param session: request database session.
    :param admission: node freshness checks.
    :param agents: mTLS client for agents, if configured.
    """
    return NetworkingService(session, admission, agents)


def get_vds_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admission: Annotated[Admission, Depends(get_admission)],
    agents: Annotated[AgentClient | None, Depends(get_agent_client)],
    policy: Annotated[FreshnessPolicy, Depends(get_policy)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> VdsService:
    """
    Build the cluster Distributed Virtual Switch (vDS) and port-group reconciliation service.

    :param session: request database session.
    :param admission: node freshness verifier.
    :param agents: mTLS agent client, if configured.
    :param policy: node freshness policy.
    :param clock: current UTC clock.
    """
    return VdsService(session, admission, agents, policy, clock)


def get_storage_ops_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admission: Annotated[Admission, Depends(get_admission)],
    management: Annotated[ManagementService, Depends(get_management_service)],
    agents: Annotated[AgentClient | None, Depends(get_agent_client)],
    store: Annotated[ImageStore | None, Depends(get_image_store)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> StorageOpsService:
    """
    Build the storage pool, policy, ISO library, disk move and OVA operations service.

    :param session: request database session.
    :param admission: node readiness and task helpers.
    :param management: VM layout helpers.
    :param agents: mTLS client for agents, if configured.
    :param store: backend image/ISO store, if configured.
    :param clock: current UTC clock.
    """
    return StorageOpsService(session, admission, management, StorageRuntime(clock, agents=agents, store=store))


def get_datastore_cluster_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    ops_service: Annotated[StorageOpsService, Depends(get_storage_ops_service)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> DatastoreClusterService:
    """
    Build the datastore cluster and SDRS orchestration service.

    :param session: request database session.
    :param ops_service: facade storage service used to schedule disk migrations.
    :param clock: current UTC clock.
    """
    return DatastoreClusterService(session, ops_service, clock)


def get_disk_control_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    agents: Annotated[AgentClient | None, Depends(get_agent_client)],
) -> DiskControlService:
    """
    Build the disk QoS, space reclamation, compliance, and source discovery service.

    :param session: request database session.
    :param agents: mTLS client for agents, if configured.
    """
    return DiskControlService(session, agents)


def get_console_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admission: Annotated[Admission, Depends(get_admission)],
    clock: Annotated[Clock, Depends(get_clock)],
    backend_id: Annotated[uuid.UUID, Depends(get_backend_id)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
    agents: Annotated[AgentClient | None, Depends(get_agent_client)],
) -> ConsoleService:
    """
    Build the console service.

    :param session: the request's database session.
    :param admission: node readiness checks.
    :param clock: the source of the current time.
    :param backend_id: this backend process.
    :param settings: holds optional shared console HMAC secret.
    :param agents: mTLS agent client for VM screenshots, if configured.
    :return: The console service.
    """
    return ConsoleService(
        session, admission, ConsoleWorker(clock, backend_id, secret=settings.console_secret), agents=agents
    )


def get_console_relay(
    database: Annotated[Database, Depends(get_database)],
    policy: Annotated[FreshnessPolicy, Depends(get_policy)],
    clock: Annotated[Clock, Depends(get_clock)],
    backend_id: Annotated[uuid.UUID, Depends(get_backend_id)],
    agents: Annotated[AgentClient | None, Depends(get_agent_client)],
) -> ConsoleRelay:
    """
    Build the relay that pumps console frames.

    :param database: where console sessions are stored.
    :param policy: the freshness thresholds.
    :param clock: the source of the current time.
    :param backend_id: this backend process.
    :param agents: the client for agents, if configured.
    :return: The relay that pumps console frames.
    """
    return ConsoleRelay(database, policy, ConsoleWorker(clock, backend_id), agents)


def get_image_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    store: Annotated[ImageStore | None, Depends(get_image_store)],
    agents: Annotated[AgentClient | None, Depends(get_agent_client)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> ImageService:
    """
    Build the image service.

    :param session: the request's database session.
    :param store: where image bytes live, if configured.
    :param agents: mTLS client for agent pool-backed image uploads, if configured.
    :param clock: the source of the current time.
    :return: The image service.
    """
    return ImageService(session, store, clock, agents=agents)


def get_template_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
) -> TemplateService:
    """
    Build the template service.

    :param session: the request's database session.
    :return: The template service.
    """
    return TemplateService(session)


def get_library_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    store: Annotated[ImageStore | None, Depends(get_image_store)],
    agents: Annotated[AgentClient | None, Depends(get_agent_client)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> LibraryService:
    """
    Build the Content Library and OS Customization Specification service.

    :param session: request database session.
    :param store: optional image artifact store.
    :param agents: optional mTLS agent client for direct pool URL downloads.
    :param clock: clock source.
    :return: The Content Library and OS Customization Specification service.
    """
    return LibraryService(session, StorageRuntime(clock, agents=agents, store=store))


def get_online_ops_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admission: Annotated[Admission, Depends(get_admission)],
    provisioning: Annotated[ProvisioningService, Depends(get_provisioning_service)],
) -> OnlineOpsService:
    """
    Build the online VM operations service (hot-plug, resize, clone).

    :param session: request database session.
    :param admission: lock/quota/idempotency helper.
    :param provisioning: MAC/placement helper.
    :return: The online VM operations service (hot-plug, resize, clone).
    """
    return OnlineOpsService(session, admission, provisioning)


def get_resilience_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admission: Annotated[Admission, Depends(get_admission)],
    agents: Annotated[AgentClient | None, Depends(get_agent_client)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> ResilienceService:
    """
    Build the Live Migration, Cluster HA/DRS and Fault Tolerance service.

    :param session: request database session.
    :param admission: shared VM lock, node readiness and task queue helper.
    :param agents: optional mTLS agent client for prepare/fence peer calls.
    :param clock: current UTC clock.
    :return: The Live Migration, Cluster HA/DRS and Fault Tolerance service.
    """
    return ResilienceService(session, admission, agents, clock)
