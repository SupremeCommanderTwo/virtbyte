"""
Pydantic v2 API schemas for vLCM-style cluster host compliance profiles and rolling remediation.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.models import HostComplianceProfile, HostRemediationRun

__all__ = [
    "ClusterComplianceReportView",
    "HostComplianceProfileUpdate",
    "HostComplianceProfileView",
    "HostDriftView",
    "HostRemediationNodeResultView",
    "HostRemediationRequest",
    "HostRemediationRunView",
]


class _Strict(BaseModel):
    """
    Base API model rejecting unknown fields.
    """

    model_config = ConfigDict(extra="forbid")


class HostComplianceProfileUpdate(_Strict):
    """
    Upsert payload defining cluster-wide host baseline requirements.
    """

    require_kvm: bool = True
    required_pools: list[str] = Field(default=[])
    required_networks: list[str] = Field(default=[])
    required_capabilities: list[str] = Field(default=[])
    max_pending_security_patches: int = Field(default=0, ge=0, le=1000)
    auto_evacuate: bool = True


class HostComplianceProfileView(BaseModel):
    """
    Serialized cluster host compliance baseline profile.
    """

    cluster_id: UUID
    require_kvm: bool
    required_pools: list[str]
    required_networks: list[str]
    required_capabilities: list[str]
    max_pending_security_patches: int
    auto_evacuate: bool
    updated_at: datetime | None = None

    @classmethod
    def of(cls, cluster_id: UUID, profile: HostComplianceProfile | None) -> HostComplianceProfileView:
        """
        Build a ``HostComplianceProfileView`` with safe defaults if no profile row exists yet.

        :param cluster_id: cluster UUID.
        :param profile: optional ORM row.
        :return: A ``HostComplianceProfileView`` with safe defaults if no profile row exists yet.
        """
        if profile is None:
            return cls(
                cluster_id=cluster_id,
                require_kvm=True,
                required_pools=[],
                required_networks=[],
                required_capabilities=[],
                max_pending_security_patches=0,
                auto_evacuate=True,
                updated_at=None,
            )

        return cls(
            cluster_id=cluster_id,
            require_kvm=profile.require_kvm,
            required_pools=list(profile.required_pools or []),
            required_networks=list(profile.required_networks or []),
            required_capabilities=list(profile.required_capabilities or []),
            max_pending_security_patches=profile.max_pending_security_patches,
            auto_evacuate=profile.auto_evacuate,
            updated_at=profile.updated_at,
        )


class HostDriftView(BaseModel):
    """
    Compliance verdict for one host node inside a cluster scan.
    """

    node_id: UUID
    node_name: str
    status: str
    maintenance: bool
    compliant: bool
    needs_patching: bool
    pending_security_patches: int
    drift_reasons: list[str]


class ClusterComplianceReportView(BaseModel):
    """
    Full cluster compliance summary across all enrolled nodes.
    """

    cluster_id: UUID
    profile: HostComplianceProfileView
    compliant_count: int
    drifted_count: int
    nodes: list[HostDriftView]


class HostRemediationRequest(_Strict):
    """
    Options for triggering rolling sequential cluster remediation.
    """

    reason: str = Field(default="vLCM rolling remediation", min_length=1, max_length=256)
    stage: Literal["verify", "stage", "complete"] = "complete"
    reboot_if_needed: bool = False
    timeout_seconds: int = Field(default=60, ge=5, le=600)
    node_ids: list[UUID] | None = None


class HostRemediationNodeResultView(BaseModel):
    """
    Outcome for one host processed during a rolling cluster remediation run.
    """

    node_id: UUID
    node_name: str
    outcome: Literal["remediated", "skipped", "failed"]
    detail: str
    evacuated_vms: int = 0
    upgraded_packages: int = 0


class HostRemediationRunView(BaseModel):
    """
    Recorded rolling cluster remediation sweep.
    """

    id: UUID
    cluster_id: UUID
    actor: str
    status: str
    nodes_total: int
    nodes_remediated: int
    nodes_failed: int
    results: list[HostRemediationNodeResultView]
    created_at: datetime

    @classmethod
    def of(cls, run: HostRemediationRun) -> HostRemediationRunView:
        """
        Build ``HostRemediationRunView`` from ORM instance.

        :param run: ORM remediation run row.
        :return: ``HostRemediationRunView`` from ORM instance.
        """
        return cls(
            id=run.id,
            cluster_id=run.cluster_id,
            actor=run.actor,
            status=run.status,
            nodes_total=run.nodes_total,
            nodes_remediated=run.nodes_remediated,
            nodes_failed=run.nodes_failed,
            results=[HostRemediationNodeResultView.model_validate(item) for item in (run.results or [])],
            created_at=run.created_at,
        )
