"""
Invitation routes for the browser, and the agent's bootstrap route.
"""

import asyncio
import re
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, status

from virtbyte_backend.dependencies import (
    get_bootstrap_endpoints,
    get_enrollment_pin,
    get_enrollment_service,
    get_request_id,
    get_settings,
    platform_admin,
    require_csrf,
)
from virtbyte_backend.domain.bootstrap import BootstrapEndpoints, EnrollmentTarget
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.schemas.enrollment import (
    EnrollRequest,
    EnrollResult,
    InvitationCreate,
    InvitationCreated,
    InvitationPage,
    InvitationView,
    RenewRequest,
)
from virtbyte_backend.schemas.pagination import ForwardPageParams
from virtbyte_backend.services.enrollment import EnrollmentService
from virtbyte_backend.settings import BackendSettings

__all__ = ["bootstrap_router", "router"]

MAX_BOOTSTRAP_BODY: Final[int] = 24 * 1024
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{20,128}")

router = APIRouter(prefix="/api/v1/clusters/{cluster_id}/enrollments", tags=["enrollment"])
bootstrap_router = APIRouter(prefix="/agent/v1", tags=["bootstrap"])


@router.post("", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_csrf)])
async def create_invitation(
    cluster_id: UUID,
    body: InvitationCreate,
    principal: Annotated[Principal, Depends(platform_admin)],
    enrollment: Annotated[EnrollmentService, Depends(get_enrollment_service)],
    endpoints: Annotated[BootstrapEndpoints, Depends(get_bootstrap_endpoints)],
    pin: Annotated[str | None, Depends(get_enrollment_pin)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> InvitationCreated:
    """
    Create a single-use invitation for a new node.

    :param cluster_id: the cluster the node will join.
    :param body: the node's name, kind and agent URL.
    :param principal: the platform admin creating it.
    :param enrollment: the enrollment service.
    :param endpoints: where agents and the bootstrap listener are reached.
    :param pin: the fingerprint agents pin for the enrollment listener, if configured.
    :param request_id: correlates the audit event with this request.
    """
    return await enrollment.create_invitation(
        cluster_id, body, audit=AuditContext(principal.actor, request_id), target=EnrollmentTarget(endpoints, pin)
    )


@router.get("", dependencies=[Depends(platform_admin)])
async def list_invitations(
    page: Annotated[ForwardPageParams, Depends()],
    cluster_id: UUID,
    enrollment: Annotated[EnrollmentService, Depends(get_enrollment_service)],
) -> InvitationPage:
    """
    List a cluster's invitations a page at a time.

    :param page: cursor and requested page size.
    :param cluster_id: the cluster.
    :param enrollment: the enrollment service.
    :return: A cluster's invitations a page at a time.
    """
    return await enrollment.list_invitations(cluster_id, page=page)


@router.get("/{enrollment_id}", dependencies=[Depends(platform_admin)])
async def get_invitation(
    cluster_id: UUID,
    enrollment_id: UUID,
    enrollment: Annotated[EnrollmentService, Depends(get_enrollment_service)],
) -> InvitationView:
    """
    Return one invitation.

    :param cluster_id: the cluster.
    :param enrollment_id: the invitation.
    :param enrollment: the enrollment service.
    :return: One invitation.
    """
    return await enrollment.get_invitation(cluster_id, enrollment_id)


@router.post("/{enrollment_id}/revoke", dependencies=[Depends(require_csrf)])
async def revoke_invitation(
    cluster_id: UUID,
    enrollment_id: UUID,
    principal: Annotated[Principal, Depends(platform_admin)],
    enrollment: Annotated[EnrollmentService, Depends(get_enrollment_service)],
    request_id: Annotated[str, Depends(get_request_id)],
) -> InvitationView:
    """
    Revoke an unused invitation.

    :param cluster_id: the cluster.
    :param enrollment_id: the invitation.
    :param principal: the platform admin revoking it.
    :param enrollment: the enrollment service.
    :param request_id: correlates the audit event with this request.
    """
    return await enrollment.revoke_invitation(
        cluster_id, enrollment_id, audit=AuditContext(principal.actor, request_id)
    )


@bootstrap_router.post("/enroll")
async def enroll(
    body: EnrollRequest,
    request: Request,
    enrollment: Annotated[EnrollmentService, Depends(get_enrollment_service)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
    authorization: str = Header(default=""),
) -> EnrollResult:
    """
    Redeem an invitation. The only authority is the bearer token.

    :param body: the agent's certificate signing request.
    :param request: the request being served.
    :param enrollment: the enrollment service.
    :param settings: the CA that signs the backend's client certificate.
    :param authorization: ``Bearer <invitation token>``.
    :raises HTTPException: 403 for every refusal, without saying why.
    """
    token = authorization.removeprefix("Bearer ").strip()
    client_ca = settings.agent_client_ca
    if not TOKEN_PATTERN.fullmatch(token) or client_ca is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "enrollment refused")

    async with request.app.state.admission_slots:
        admitted = await enrollment.admit(token, body.csr_pem)

    return EnrollResult(
        node_id=admitted.node_id,
        cluster_id=admitted.cluster_id,
        agent_endpoint=admitted.agent_endpoint,
        certificate_chain_pem=admitted.certificate_chain_pem,
        client_ca_pem=client_ca.read_text(encoding="ascii"),
    )


@bootstrap_router.post("/renew")
async def renew(
    body: RenewRequest,
    request: Request,
    enrollment: Annotated[EnrollmentService, Depends(get_enrollment_service)],
    settings: Annotated[BackendSettings, Depends(get_settings)],
) -> EnrollResult:
    """
    Renew an enrolled or registered node's leaf certificate using proof of key possession.

    :param body: node id, current leaf cert, new CSR and key-possession signature.
    :param request: the HTTP request.
    :param enrollment: enrollment/issuance service.
    :param settings: holds the client CA PEM.
    :raises HTTPException: 403 if renewal is refused.
    """
    client_ca = settings.agent_client_ca
    if client_ca is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "renewal refused")

    async with request.app.state.admission_slots:
        admitted = await enrollment.renew_certificate(
            node_id=body.node_id,
            current_cert_pem=body.current_cert_pem,
            csr_pem=body.csr_pem,
            proof_signature_b64=body.proof_signature_b64,
        )

    return EnrollResult(
        node_id=admitted.node_id,
        cluster_id=admitted.cluster_id,
        agent_endpoint=admitted.agent_endpoint,
        certificate_chain_pem=admitted.certificate_chain_pem,
        client_ca_pem=client_ca.read_text(encoding="ascii"),
    )


def attach_bootstrap(app: FastAPI) -> None:
    """
    Mount the bootstrap route and its admission limit on an application.

    :param app: the bootstrap application.
    """
    app.state.admission_slots = asyncio.Semaphore(16)
    app.include_router(bootstrap_router)
