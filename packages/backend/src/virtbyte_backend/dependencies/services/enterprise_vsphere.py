"""
Dependency providers for enterprise vSphere features (tags, vApps, compliance, folders, DPM, KMS, Federation).
"""

from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.dependencies.session import get_db_session
from virtbyte_backend.dependencies.state import get_agent_client, get_clock, get_policy, get_settings
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.integrations.agent import AgentClient
from virtbyte_backend.services.folders import FolderService
from virtbyte_backend.services.host_compliance import HostComplianceService
from virtbyte_backend.services.kms_federation import KmsFederationService
from virtbyte_backend.services.resilience.proactive_dpm import ProactiveDpmService
from virtbyte_backend.services.tags import TagService
from virtbyte_backend.services.vapps import VappService
from virtbyte_backend.settings import BackendSettings

__all__ = [
    "get_folder_service",
    "get_host_compliance_service",
    "get_kms_federation_service",
    "get_proactive_dpm_service",
    "get_tag_service",
    "get_vapp_service",
]


def get_tag_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    clock: Annotated[Clock, Depends(get_clock)],
) -> TagService:
    """
    Build the vSphere tag categories, tags, and bulk VM actions service.

    :param session: request database session.
    :param clock: clock source.
    :return: The vSphere tag categories, tags, and bulk VM actions service.
    """
    return TagService(session, clock)


def get_vapp_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    clock: Annotated[Clock, Depends(get_clock)],
) -> VappService:
    """
    Build the multi-tier vApp lifecycle and orchestration service.

    :param session: request database session.
    :param clock: clock source.
    :return: The multi-tier vApp lifecycle and orchestration service.
    """
    return VappService(session, clock)


def get_host_compliance_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    policy: Annotated[FreshnessPolicy, Depends(get_policy)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> HostComplianceService:
    """
    Build the cluster host compliance and rolling remediation service.

    :param session: request database session.
    :param policy: node freshness policy.
    :param clock: clock source.
    :return: The cluster host compliance and rolling remediation service.
    """
    return HostComplianceService(session, policy, clock)


def get_folder_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    clock: Annotated[Clock, Depends(get_clock)],
) -> FolderService:
    """
    Build the nested inventory folder service.

    :param session: request database session.
    :param clock: clock source.
    :return: The nested inventory folder service.
    """
    return FolderService(session, clock)


def get_proactive_dpm_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    policy: Annotated[FreshnessPolicy, Depends(get_policy)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> ProactiveDpmService:
    """
    Build the Proactive HA & Distributed Power Management (DPM) service.

    :param session: request database session.
    :param policy: node freshness policy.
    :param clock: clock source.
    :return: The Proactive HA & Distributed Power Management (DPM) service.
    """
    return ProactiveDpmService(session, policy, clock)


def get_kms_federation_service(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    agents: Annotated[AgentClient | None, Depends(get_agent_client)],
    clock: Annotated[Clock, Depends(get_clock)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> KmsFederationService:
    """
    Build the KMS disk encryption and multi-site control-plane federation service.

    :param session: request database session.
    :param agents: optional mTLS agent client.
    :param clock: current UTC clock.
    :param settings: backend settings supplying envelope master secret.
    :return: The KMS disk encryption and multi-site control-plane federation service.
    """
    master = settings.backup_encryption_key or "virtbyte-local-dev-kms-kek"
    return KmsFederationService(session, agents, clock, master_secret=master)
