"""
Enrollment status models, CSR parsing, and invitation validation helpers.
"""

import datetime as dt
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit
from uuid import UUID

from cryptography import x509

from virtbyte_backend.domain.freshness import NodeStatus
from virtbyte_backend.errors import AdmissionError, EnrollmentError
from virtbyte_backend.models import Enrollment
from virtbyte_backend.security.issuer import InvalidCsrError, ParsedCsr, agent_url_hosts, parse_csr
from virtbyte_backend.settings import is_loopback_host

__all__ = [
    "SHOWN_STATUSES",
    "Admitted",
    "EnrollmentStatus",
    "admitted_result",
    "names_for_endpoint",
    "parse_enrollment_csr",
    "redeemable_enrollment",
    "require_unexpired",
    "require_unused",
]


class EnrollmentStatus(StrEnum):
    """
    The states an invitation can be shown in.
    """

    READY = "ready"
    EXPIRED = "expired"
    REVOKED = "revoked"
    AWAITING_REPORT = "awaiting_report"
    ONLINE = "online"
    DEGRADED = "degraded"


SHOWN_STATUSES = {
    NodeStatus.REVOKED: EnrollmentStatus.REVOKED,
    NodeStatus.JOINING: EnrollmentStatus.AWAITING_REPORT,
    NodeStatus.ONLINE: EnrollmentStatus.ONLINE,
}


@dataclass(frozen=True, slots=True)
class Admitted:
    """
    What an agent receives when it is admitted.
    """

    node_id: UUID
    cluster_id: UUID
    agent_endpoint: str
    certificate_chain_pem: str


def parse_enrollment_csr(csr_pem: str) -> ParsedCsr:
    """
    Verify a certificate signing request.

    :param csr_pem: the agent's request.
    :raises AdmissionError: if it is not acceptable.
    """
    try:
        return parse_csr(csr_pem)
    except InvalidCsrError as error:
        raise AdmissionError("bad CSR") from error


def redeemable_enrollment(enrollment: Enrollment | None) -> Enrollment:
    """
    Return the invitation, refusing an unknown or revoked one.

    :param enrollment: what the token matched, if anything.
    :raises AdmissionError: if there is nothing to redeem.
    :return: The invitation, refusing an unknown or revoked one.
    """
    if enrollment is None or enrollment.revoked:
        raise AdmissionError("unknown or revoked invitation")

    return enrollment


def require_unexpired(enrollment: Enrollment, now: dt.datetime) -> None:
    """
    Refuse an invitation past its lifetime.

    :param enrollment: the invitation.
    :param now: the current time.
    :raises AdmissionError: if it expired.
    """
    if enrollment.expires_at <= now:
        raise AdmissionError("expired invitation")


def require_unused(enrollment: Enrollment) -> None:
    """
    Refuse to revoke an invitation that already admitted a node.

    :param enrollment: the invitation.
    :raises EnrollmentError: if it was consumed.
    """
    if enrollment.csr_hash is not None:
        raise EnrollmentError("consumed invitation: revoke the node instead")


def names_for_endpoint(endpoint: str) -> tuple[str, list[x509.GeneralName]]:
    """
    Extract verified SAN hostnames/IPs for an enrolled agent's origin URL.

    :param endpoint: agent HTTPS origin URL.
    """
    kind = "local" if is_loopback_host(urlsplit(endpoint).hostname) else "remote"
    return agent_url_hosts(endpoint, kind=kind)


def admitted_result(enrollment: Enrollment, chain_pem: str) -> Admitted:
    """
    Describe an admission to the agent.

    :param enrollment: the redeemed invitation.
    :param chain_pem: the agent's certificate chain.
    :return: An admission to the agent.
    """
    return Admitted(
        node_id=enrollment.node_id,
        cluster_id=enrollment.cluster_id,
        agent_endpoint=enrollment.agent_endpoint,
        certificate_chain_pem=chain_pem,
    )
