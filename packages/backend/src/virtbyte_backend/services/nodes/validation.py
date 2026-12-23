"""
Node observation mapping, certificate/endpoint validation, and maintenance transition rules.
"""

from datetime import datetime
from typing import Final
from urllib.parse import urlsplit

from virtbyte_backend.errors import (
    InvalidMaintenanceReasonError,
    InvalidRequestError,
    MaintenanceConflictError,
    NodeRevokedError,
)
from virtbyte_backend.models import Node
from virtbyte_backend.security.issuer import (
    InvalidAgentUrlError,
    InvalidCsrError,
    agent_url_hosts,
    parse_certificate_fingerprint,
)
from virtbyte_backend.settings import is_loopback_host
from virtbyte_contracts.observation import NodeObservation

__all__ = [
    "MAINTENANCE_ACTIONS",
    "apply_observation",
    "entering_reason",
    "require_changeable",
    "validated_endpoint",
    "validated_pin",
    "validated_reason",
]

MAX_REASON_LENGTH: Final[int] = 512
MAINTENANCE_ACTIONS = {True: "node.maintenance.enter", False: "node.maintenance.leave"}


def require_changeable(node: Node, expected_version: int) -> None:
    """
    Refuse a change to a revoked node or one the caller saw an old version of.

    :param node: the locked node.
    :param expected_version: the ``configuration_version`` the caller saw.
    :raises NodeRevokedError: if the node is revoked.
    :raises MaintenanceConflictError: if the version is stale.
    """
    if node.revoked:
        raise NodeRevokedError(str(node.id))

    if node.configuration_version != expected_version:
        raise MaintenanceConflictError(str(node.id))


def apply_observation(node: Node, observation: NodeObservation, now: datetime) -> None:
    """
    Copy a successful poll onto the node.

    :param node: the locked node.
    :param observation: what the agent reported.
    :param now: the current time.
    """
    node.last_seen_at = node.last_attempt_at = now
    node.connection_error = None

    node.collected_at_unix_ms = observation.collected_at_unix_ms

    node.host_error = observation.host_error
    node.hypervisor_error = observation.hypervisor_error
    node.capabilities = observation.capabilities

    if observation.host is not None:
        node.host = observation.host.model_dump(mode="json")
        node.host_received_at = now

    if observation.hypervisor is not None:
        node.hypervisor = observation.hypervisor.model_dump(mode="json")
        node.hypervisor_received_at = now


def validated_reason(enabled: bool, reason: str | None) -> str | None:
    """
    Return the trimmed reason, or ``None`` when leaving maintenance.

    :param enabled: whether maintenance is being entered.
    :param reason: the caller's reason.
    :raises InvalidMaintenanceReasonError: if entering without a valid reason, or
        leaving with one.
    :return: The trimmed reason, or ``None`` when leaving maintenance.
    """
    if enabled:
        return entering_reason(reason or "")

    if reason is not None:
        raise InvalidMaintenanceReasonError("a reason is only given when entering maintenance")

    return None


def validated_endpoint(url: str) -> str:
    """
    Validate and normalize an agent HTTPS origin for local or remote registration.

    :param url: raw agent endpoint URL.
    :raises InvalidRequestError: if the URL is invalid.
    """
    host = urlsplit(url).hostname
    kind = "local" if is_loopback_host(host) else "remote"
    try:
        endpoint, _ = agent_url_hosts(url, kind=kind)
    except InvalidAgentUrlError as error:
        raise InvalidRequestError(str(error)) from error

    return endpoint


def validated_pin(*, certificate_pem: str | None, certificate_sha256: str | None) -> bytes:
    """
    Validate manual certificate PEM or hex SHA-256 pin material.

    :param certificate_pem: optional leaf certificate PEM.
    :param certificate_sha256: optional SHA-256 hex digest.
    :raises InvalidRequestError: if invalid.
    """
    try:
        return parse_certificate_fingerprint(certificate_pem=certificate_pem, certificate_sha256=certificate_sha256)
    except InvalidCsrError as error:
        raise InvalidRequestError(str(error)) from error


def entering_reason(reason: str) -> str:
    """
    Return a reason for entering maintenance, trimmed and checked.

    :param reason: the caller's text.
    :raises InvalidMaintenanceReasonError: if it is empty, long or has control
        characters.
    :return: A reason for entering maintenance, trimmed and checked.
    """
    trimmed = reason.strip()
    if not 1 <= len(trimmed) <= MAX_REASON_LENGTH:
        raise InvalidMaintenanceReasonError("reason must be 1 to 512 characters")

    if any(ord(character) < 32 or ord(character) == 127 for character in trimmed):
        raise InvalidMaintenanceReasonError("reason must not contain control characters")

    return trimmed
