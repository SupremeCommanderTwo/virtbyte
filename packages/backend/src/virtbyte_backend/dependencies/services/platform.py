"""
Dependency providers for platform, identity, cluster, host, monitoring, automation, HA, and extensions services.
"""

import uuid
from typing import Annotated

import httpx
from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.db import Database
from virtbyte_backend.dependencies.session import get_db_session
from virtbyte_backend.dependencies.state import (
    get_agent_client,
    get_backend_id,
    get_clock,
    get_database,
    get_issuer,
    get_oidc,
    get_oidc_transport,
    get_policy,
    get_settings,
)
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.integrations.agent import AgentClient
from virtbyte_backend.integrations.oidc import OidcProvider
from virtbyte_backend.security.issuer import NodeIssuer
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.clusters import ClusterService
from virtbyte_backend.services.enrollment import EnrollmentService
from virtbyte_backend.services.enterprise import IdentityAdminService, TenancyService
from virtbyte_backend.services.extensions import ExtensionsService
from virtbyte_backend.services.extensions.service import VaultOptions
from virtbyte_backend.services.health import HealthService
from virtbyte_backend.services.host_lifecycle import HostLifecycleService
from virtbyte_backend.services.identity import IdentityService
from virtbyte_backend.services.inventory import InventoryService
from virtbyte_backend.services.nodes import NodeService
from virtbyte_backend.services.operations_ha import AutomationService, ClusterHaService, MonitoringService
from virtbyte_backend.services.operations_ha.notifications import AlertDeliveryConfig
from virtbyte_backend.services.projects import ProjectService
from virtbyte_backend.services.sign_in import SignInOptions, SignInService
from virtbyte_backend.services.user_quotas import UserQuotaService
from virtbyte_backend.settings import BackendSettings

__all__ = [
    "get_automation_service",
    "get_cluster_service",
    "get_enrollment_service",
    "get_extensions_service",
    "get_ha_service",
    "get_health_service",
    "get_host_lifecycle_service",
    "get_identity_admin_service",
    "get_identity_service",
    "get_inventory_service",
    "get_monitoring_service",
    "get_node_service",
    "get_project_service",
    "get_sign_in_service",
    "get_tenancy_service",
    "get_user_quota_service",
]


def get_admission_dep(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    policy: Annotated[FreshnessPolicy, Depends(get_policy)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> Admission:
    """
    Build shared admission helper for platform providers without circular imports.

    :param session: request database session.
    :param policy: node freshness policy.
    :param clock: current clock source.
    :return: Shared admission helper for platform providers without circular imports.
    """
    return Admission(session, policy, clock)


def get_health_service(database: Annotated[Database, Depends(get_database)]) -> HealthService:
    """
    Build the readiness service.

    :param database: the database to ask.
    :return: The readiness service.
    """
    return HealthService(database)


def get_project_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
) -> ProjectService:
    """
    Build the project service.

    :param session: the request's database session.
    :return: The project service.
    """
    return ProjectService(session)


def get_cluster_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    policy: Annotated[FreshnessPolicy, Depends(get_policy)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> ClusterService:
    """
    Build the cluster service.

    :param session: the request's database session.
    :param policy: decides which nodes count as reporting.
    :param clock: the source of the current time.
    :return: The cluster service.
    """
    return ClusterService(session, policy, clock)


def get_identity_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    clock: Annotated[Clock, Depends(get_clock)],
) -> IdentityService:
    """
    Build the identity service.

    :param session: the request's database session.
    :param clock: the source of the current time.
    :return: The identity service.
    """
    return IdentityService(session, clock=clock)


def get_sign_in_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    identity: Annotated[IdentityService, Depends(get_identity_service)],
    oidc: Annotated[OidcProvider | None, Depends(get_oidc)],
    clock: Annotated[Clock, Depends(get_clock)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
    oidc_transport: Annotated[httpx.AsyncBaseTransport | None, Depends(get_oidc_transport)],
) -> SignInService:
    """
    Build the sign-in service.

    :param session: request database session for resolving DB-configured OIDC providers.
    :param identity: remembers pending sign-ins and opens sessions.
    :param oidc: the env-configured OIDC client, or ``None`` in local mode.
    :param clock: the source of the current time.
    :param settings: backend settings supplying ``public_origin`` and primary OIDC metadata.
    :param oidc_transport: optional HTTP transport override for OIDC tests.
    :return: The sign-in service.
    """
    return SignInService(
        identity,
        SignInOptions(oidc, settings, oidc_transport),
        clock,
        session=session,
    )


def get_node_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    policy: Annotated[FreshnessPolicy, Depends(get_policy)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> NodeService:
    """
    Build the node service.

    :param session: the request's database session.
    :param policy: the freshness thresholds.
    :param clock: the source of the current time.
    :return: The node service.
    """
    return NodeService(session, policy, clock)


def get_enrollment_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    issuer: Annotated[NodeIssuer | None, Depends(get_issuer)],
    policy: Annotated[FreshnessPolicy, Depends(get_policy)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> EnrollmentService:
    """
    Build the enrollment service.

    :param session: the request's database session.
    :param issuer: signs agent certificates; ``None`` if enrollment is disabled.
    :param policy: decides whether an admitted node is online.
    :param clock: the source of the current time.
    :return: The enrollment service.
    """
    return EnrollmentService(session, issuer, policy, clock)


def get_inventory_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    policy: Annotated[FreshnessPolicy, Depends(get_policy)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> InventoryService:
    """
    Build the inventory service.

    :param session: the request's database session.
    :param policy: decides which observations are stale.
    :param clock: the source of the current time.
    :return: The inventory service.
    """
    return InventoryService(session, policy, clock)


def get_host_lifecycle_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admission: Annotated[Admission, Depends(get_admission_dep)],
    nodes: Annotated[NodeService, Depends(get_node_service)],
    agents: Annotated[AgentClient | None, Depends(get_agent_client)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> HostLifecycleService:
    """
    Build the host lifecycle service (evacuation & host patch orchestration).

    :param session: request database session.
    :param admission: node freshness helper.
    :param nodes: node maintenance service.
    :param agents: mTLS client for talking to host agents, if configured.
    :param clock: current UTC clock.
    :return: The host lifecycle service (evacuation & host patch orchestration).
    """
    return HostLifecycleService(session, admission, nodes, agents, clock)


def get_identity_admin_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    clock: Annotated[Clock, Depends(get_clock)],
    oidc_transport: Annotated[httpx.AsyncBaseTransport | None, Depends(get_oidc_transport)],
) -> IdentityAdminService:
    """
    Build the enterprise identity, custom RBAC and audit export service.

    :param session: request database session.
    :param clock: current UTC clock.
    :param oidc_transport: optional HTTP transport override for OIDC discovery tests.
    :return: The enterprise identity, custom RBAC and audit export service.
    """
    return IdentityAdminService(session, clock, oidc_transport=oidc_transport)


def get_tenancy_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admission: Annotated[Admission, Depends(get_admission_dep)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> TenancyService:
    """
    Build the tenancy metering, showback and space-quota service.

    :param session: request database session.
    :param admission: project locking helper.
    :param clock: current UTC clock.
    :return: The tenancy metering, showback and space-quota service.
    """
    return TenancyService(session, admission, clock)


def get_monitoring_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    clock: Annotated[Clock, Depends(get_clock)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> MonitoringService:
    """
    Build the monitoring telemetry, alarms, logs and capacity planning service.

    :param session: request database session.
    :param clock: current UTC clock.
    :param settings: backend runtime settings providing SMTP/webhook alert configuration.
    :return: The monitoring telemetry, alarms, logs and capacity planning service.
    """
    return MonitoringService(session, clock, delivery_config=AlertDeliveryConfig.from_settings(settings))


def get_automation_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    clock: Annotated[Clock, Depends(get_clock)],
) -> AutomationService:
    """
    Build the automation schedules, profiles and API tokens service.

    :param session: request database session.
    :param clock: current UTC clock.
    :return: The automation schedules, profiles and API tokens service.
    """
    return AutomationService(session, clock)


def get_ha_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    clock: Annotated[Clock, Depends(get_clock)],
    backend_id: Annotated[uuid.UUID, Depends(get_backend_id)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> ClusterHaService:
    """
    Build the control-plane HA replica & leader-lease service.

    :param session: request database session.
    :param clock: current UTC clock.
    :param backend_id: this backend instance UUID.
    :param settings: backend settings carrying optional console HMAC secret.
    :return: The control-plane HA replica & leader-lease service.
    """
    return ClusterHaService(session, clock, backend_id, console_secret=settings.console_secret)


def get_extensions_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    agents: Annotated[AgentClient | None, Depends(get_agent_client)],
    clock: Annotated[Clock, Depends(get_clock)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> ExtensionsService:
    """
    Build the extensions service covering QGA, host devices, S3 backup replication, NIC filters, SSH keys, and snippets.

    :param session: request database session.
    :param agents: optional mTLS agent client.
    :param clock: current UTC clock.
    :param settings: backend configuration supplying backup key settings.
    :return: The extensions service covering QGA, host devices, S3 backup replication, NIC filters, SSH
        keys, and snippets.
    """
    return ExtensionsService(
        session, agents, clock, vault_options=VaultOptions(encryption_key=settings.backup_encryption_key)
    )


def get_user_quota_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    clock: Annotated[Clock, Depends(get_clock)],
) -> UserQuotaService:
    """
    Build the per-user quota management and footprint service.

    :param session: request database session.
    :param clock: clock source.
    :return: The per-user quota management and footprint service.
    """
    return UserQuotaService(session, clock)
