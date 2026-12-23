"""
Request and response models of the nodes API.
"""

from datetime import datetime
from typing import Any, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from virtbyte_backend.domain.freshness import FreshnessPolicy, NodeFreshness, NodeStatus, is_stale, status_of
from virtbyte_backend.models import Node
from virtbyte_backend.schemas.common import unix_ms_or_none
from virtbyte_backend.schemas.pagination import ForwardPage, Identified
from virtbyte_contracts.observation import HostObservation, HypervisorObservation

__all__ = [
    "MaintenanceRequest",
    "NodeDetail",
    "NodePage",
    "NodeRegisterRequest",
    "NodeSummary",
    "OperatorTaskActionRequest",
    "ReplaceCertificateRequest",
]


class NodeSummary(Identified):
    """
    One node as the list shows it.
    """

    name: str
    cluster_id: UUID
    cluster_name: str
    status: NodeStatus
    maintenance: bool
    maintenance_reason: str | None
    configuration_version: int
    last_seen_at_unix_ms: int | None
    hostname: str | None
    logical_cpus: int | None
    memory_total_bytes: int | None
    vm_count: int | None

    @classmethod
    def of(cls, node: Node, cluster_name: str, *, now: datetime, policy: FreshnessPolicy) -> NodeSummary:
        """
        Build the list view of a node.

        :param node: the node.
        :param cluster_name: the name of its cluster.
        :param now: the current time.
        :param policy: the freshness thresholds.
        :return: The list view of a node.
        """
        host = _stored(node.host)
        hypervisor = _stored(node.hypervisor)
        degraded = bool(node.connection_error or node.host_error or node.hypervisor_error)
        return cls(
            id=node.id,
            name=node.name,
            cluster_id=node.cluster_id,
            cluster_name=cluster_name,
            status=status_of(NodeFreshness(node.revoked, node.last_seen_at, degraded), now, policy),
            maintenance=node.maintenance,
            maintenance_reason=node.maintenance_reason,
            configuration_version=node.configuration_version,
            last_seen_at_unix_ms=unix_ms_or_none(node.last_seen_at),
            hostname=host["hostname"] if host else None,
            logical_cpus=host["logical_cpus"] if host else None,
            memory_total_bytes=host["memory_total_bytes"] if host else None,
            vm_count=len(hypervisor["vms"]) if hypervisor else None,
        )


class NodeDetail(BaseModel):
    """
    A node with its last observations, each marked stale or fresh.
    """

    summary: NodeSummary
    endpoint: str
    connection_error: str | None
    host: HostObservation | None
    host_received_at_unix_ms: int | None
    host_stale: bool
    host_error: str | None
    hypervisor: HypervisorObservation | None
    hypervisor_received_at_unix_ms: int | None
    hypervisor_stale: bool
    hypervisor_error: str | None
    collected_at_unix_ms: int | None

    @classmethod
    def of(cls, node: Node, cluster_name: str, *, now: datetime, policy: FreshnessPolicy) -> NodeDetail:
        """
        Build the detail view of a node.

        :param node: the node.
        :param cluster_name: the name of its cluster.
        :param now: the current time.
        :param policy: the freshness thresholds.
        :return: The detail view of a node.
        """
        return cls(
            summary=NodeSummary.of(node, cluster_name, now=now, policy=policy),
            endpoint=node.endpoint,
            connection_error=node.connection_error,
            host=HostObservation.model_validate(node.host) if node.host else None,
            host_received_at_unix_ms=unix_ms_or_none(node.host_received_at),
            host_stale=is_stale(
                received_at=node.host_received_at,
                failed=node.host_error is not None or node.connection_error is not None,
                now=now,
                policy=policy,
            ),
            host_error=node.host_error,
            hypervisor=(HypervisorObservation.model_validate(node.hypervisor) if node.hypervisor else None),
            hypervisor_received_at_unix_ms=unix_ms_or_none(node.hypervisor_received_at),
            hypervisor_stale=is_stale(
                received_at=node.hypervisor_received_at,
                failed=node.hypervisor_error is not None or node.connection_error is not None,
                now=now,
                policy=policy,
            ),
            hypervisor_error=node.hypervisor_error,
            collected_at_unix_ms=node.collected_at_unix_ms,
        )


class NodePage(ForwardPage[NodeSummary]):
    """
    A page of nodes.
    """


class MaintenanceRequest(BaseModel):
    """
    A request to enter or leave maintenance, guarded by the caller's version.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool
    reason: str | None = Field(default=None, max_length=1024)
    expected_version: int = Field(ge=0)


class NodeRegisterRequest(BaseModel):
    """
    Manual registration of an already-provisioned node certificate and HTTPS endpoint.
    """

    model_config = ConfigDict(extra="forbid")

    cluster_id: UUID
    name: str = Field(min_length=1, max_length=128)
    agent_endpoint: str = Field(min_length=8, max_length=256)
    certificate_pem: str | None = Field(default=None, max_length=16384)
    certificate_sha256: str | None = Field(default=None, max_length=72)

    @model_validator(mode="after")
    def _one_cert_source(self) -> Self:
        """
        Require exactly one certificate source.

        :raises ValueError: if zero or both certificate sources are set.
        """
        if bool(self.certificate_pem) == bool(self.certificate_sha256):
            raise ValueError("provide either certificate_pem or certificate_sha256")

        return self


class ReplaceCertificateRequest(BaseModel):
    """
    Replace the trusted pinned leaf certificate of an active node.
    """

    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=0)
    certificate_pem: str | None = Field(default=None, max_length=16384)
    certificate_sha256: str | None = Field(default=None, max_length=72)

    @model_validator(mode="after")
    def _one_cert_source(self) -> Self:
        """
        Require exactly one certificate source.

        :raises ValueError: if zero or both certificate sources are set.
        """
        if bool(self.certificate_pem) == bool(self.certificate_sha256):
            raise ValueError("provide either certificate_pem or certificate_sha256")

        return self


class OperatorTaskActionRequest(BaseModel):
    """
    Operator decision to retry or retire a held durable task.
    """

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=1024)


def _stored(document: dict[str, Any] | None) -> dict[str, Any] | None:
    """
    Return a stored observation document, or ``None``.

    :param document: the JSON column.
    :return: A stored observation document, or ``None``.
    """
    return document or None
