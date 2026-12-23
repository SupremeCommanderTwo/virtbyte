"""
Request and response models of the enrollment API.
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from virtbyte_backend.models import Enrollment
from virtbyte_backend.schemas.common import unix_ms
from virtbyte_backend.schemas.pagination import ForwardPage, Identified

__all__ = [
    "EnrollRequest",
    "EnrollResult",
    "InvitationCreate",
    "InvitationCreated",
    "InvitationPage",
    "InvitationView",
    "RenewRequest",
]


class InvitationCreate(BaseModel):
    """
    The request to invite a node.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    kind: Literal["local", "remote"]
    # Required for a remote host; a local host defaults to the configured local URL.
    agent_url: str | None = Field(default=None, max_length=256)


class InvitationView(Identified):
    """
    An invitation; it never contains the token.
    """

    cluster_id: UUID
    node_id: UUID
    name: str
    kind: str
    status: str
    agent_url: str
    expires_at_unix_ms: int

    @classmethod
    def of(cls, enrollment: Enrollment, status: str) -> InvitationView:
        """
        Describe an invitation.

        :param enrollment: the invitation.
        :param status: what became of it: ready, expired, revoked, awaiting report, online or degraded.
        :return: An invitation.
        """
        return cls(
            id=enrollment.id,
            cluster_id=enrollment.cluster_id,
            node_id=enrollment.node_id,
            name=enrollment.name,
            kind=enrollment.kind,
            status=status,
            agent_url=enrollment.agent_endpoint,
            expires_at_unix_ms=unix_ms(enrollment.expires_at),
        )


class InvitationCreated(BaseModel):
    """
    A new invitation. The token is shown once and is never retrievable again.
    """

    enrollment: InvitationView
    token: str
    command: str
    server_pin: str


class InvitationPage(ForwardPage[InvitationView]):
    """
    A page of invitations.
    """


class EnrollRequest(BaseModel):
    """
    What an agent sends to redeem an invitation.
    """

    model_config = ConfigDict(extra="forbid")

    csr_pem: str = Field(max_length=8192)


class RenewRequest(BaseModel):
    """
    Authenticated agent certificate renewal proof and CSR.
    """

    model_config = ConfigDict(extra="forbid")

    node_id: UUID
    current_cert_pem: str = Field(max_length=16384)
    csr_pem: str = Field(max_length=8192)
    proof_signature_b64: str = Field(max_length=512)


class EnrollResult(BaseModel):
    """
    What an agent receives: public material only.
    """

    node_id: UUID
    cluster_id: UUID
    agent_endpoint: str
    certificate_chain_pem: str
    client_ca_pem: str
