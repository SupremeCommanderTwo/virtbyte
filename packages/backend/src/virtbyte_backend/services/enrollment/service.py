"""
Invitation lifecycle, agent bootstrap admission, and node certificate renewal.
"""

import datetime as dt
from typing import Final
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.domain.bootstrap import EnrollmentTarget
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.freshness import FreshnessPolicy, NodeFreshness, status_of
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.errors import (
    AdmissionError,
    ClusterNotFoundError,
    EnrollmentDisabledError,
    EnrollmentNotFoundError,
    InvitationQuotaError,
)
from virtbyte_backend.models import Enrollment, Node
from virtbyte_backend.repositories.audit import AuditRepository, ManagementAuditTarget
from virtbyte_backend.repositories.clusters import ClusterRepository
from virtbyte_backend.repositories.enrollments import EnrollmentRepository
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.schemas.enrollment import InvitationCreate, InvitationCreated, InvitationPage, InvitationView
from virtbyte_backend.schemas.pagination import ForwardPageParams
from virtbyte_backend.security.issuer import NodeIssuer, ParsedCsr, agent_url_hosts, verify_possession_signature
from virtbyte_backend.security.tokens import hash_token, new_token
from virtbyte_backend.services.enrollment.invitations import (
    SHOWN_STATUSES,
    Admitted,
    EnrollmentStatus,
    admitted_result,
    names_for_endpoint,
    parse_enrollment_csr,
    redeemable_enrollment,
    require_unexpired,
    require_unused,
)

__all__ = ["EnrollmentService"]

INVITATION_LIFETIME = dt.timedelta(minutes=15)
MAX_ACTIVE_INVITATIONS: Final[int] = 100
LOCAL_KIND: Final[str] = "local"


class EnrollmentService:
    """
    Invitation lifecycle and the redemption an agent performs.
    """

    def __init__(self, session: AsyncSession, issuer: NodeIssuer | None, policy: FreshnessPolicy, clock: Clock) -> None:
        """
        Create the service.

        :param session: the request's database session; the caller commits it.
        :param issuer: signs agent certificates; ``None`` if enrollment is disabled.
        :param policy: decides whether an admitted node is online or degraded.
        :param clock: the source of the current time.
        """
        self._enrollments = EnrollmentRepository(session)
        self._clusters = ClusterRepository(session)
        self._nodes = NodeRepository(session)
        self._audit = AuditRepository(session)

        self._issuer = issuer
        self._policy = policy
        self._clock = clock

    def require_enabled(self, pin: str | None) -> str:
        """
        Return the enrollment listener's pin, refusing when enrollment is not configured.

        :param pin: the listener's fingerprint, if configured.
        :raises EnrollmentDisabledError: if enrollment is disabled.
        :return: The enrollment listener's pin, refusing when enrollment is not configured.
        """
        if self._issuer is None or pin is None:
            raise EnrollmentDisabledError("enrollment is disabled")

        return pin

    async def create_invitation(
        self,
        cluster_id: UUID,
        new: InvitationCreate,
        *,
        target: EnrollmentTarget,
        audit: AuditContext,
    ) -> InvitationCreated:
        """
        Create a single-use invitation; its token and install command are returned only here.

        :param cluster_id: the cluster the node will join.
        :param new: the node's name, kind and agent URL.
        :param target: bootstrap listener endpoints and fingerprint.
        :param audit: actor and request correlation ID.

        """
        server_pin = self.require_enabled(target.pin)
        name, kind = new.name.strip(), new.kind
        endpoint, _ = agent_url_hosts(target.endpoints.agent_url(kind, new.agent_url), kind=kind)

        token = new_token()
        now = self._clock()
        enrollment = Enrollment(
            cluster_id=cluster_id,
            name=name,
            kind=kind,
            token_hash=hash_token(token),
            agent_endpoint=endpoint,
            expires_at=now + INVITATION_LIFETIME,
        )

        await self._require_cluster(cluster_id)
        await self._require_quota(cluster_id, now)
        await self._enrollments.add(enrollment)
        self._record(enrollment, "enrollment.create", audit, name=name)
        return InvitationCreated(
            enrollment=InvitationView.of(enrollment, EnrollmentStatus.READY.value),
            token=token,
            command=target.endpoints.install_command(kind, server_pin),
            server_pin=server_pin,
        )

    async def list_invitations(self, cluster_id: UUID, *, page: ForwardPageParams) -> InvitationPage:
        """
        Return a page of a cluster's invitations ordered by id.

        :param cluster_id: the cluster.
        :param page: cursor and requested page size.
        :return: A page of a cluster's invitations ordered by id.
        """
        rows = await self._enrollments.page(cluster_id, after=page.after, limit=page.fetch_limit)
        return InvitationPage.from_items([await self._describe(item) for item in rows], page.limit)

    async def get_invitation(self, cluster_id: UUID, enrollment_id: UUID) -> InvitationView:
        """
        Return one invitation.

        :param cluster_id: the cluster it must belong to.
        :param enrollment_id: the invitation.
        :raises EnrollmentNotFoundError: if it does not exist in that cluster.
        :return: One invitation.
        """
        enrollment = await self._find(cluster_id, enrollment_id)
        return await self._describe(enrollment)

    async def revoke_invitation(self, cluster_id: UUID, enrollment_id: UUID, *, audit: AuditContext) -> InvitationView:
        """
        Revoke an unused invitation.

        :param cluster_id: the cluster it must belong to.
        :param enrollment_id: the invitation.
        :param audit: actor and request correlation ID.

        """
        enrollment = await self._find(cluster_id, enrollment_id, lock=True)
        require_unused(enrollment)

        enrollment.revoked = True
        self._record(enrollment, "enrollment.revoke", audit)
        return await self._describe(enrollment)

    async def admit(self, token: str, csr_pem: str) -> Admitted:
        """
        Redeem an invitation: verify the CSR, create the node, issue its certificate.

        :param token: the invitation bearer token.
        :param csr_pem: the agent's certificate signing request.
        :raises AdmissionError: for any refusal; the cause is deliberately not given.
        """
        issuer = self._require_issuer()
        parsed = parse_enrollment_csr(csr_pem)
        now = self._clock()

        found = await self._enrollments.lock_by_token(hash_token(token))
        enrollment = redeemable_enrollment(found)
        if enrollment.csr_hash is not None:
            return await self._replay(enrollment, parsed.csr_sha256)

        require_unexpired(enrollment, now)
        return await self._consume(issuer, enrollment, parsed, now)

    async def renew_certificate(
        self,
        *,
        node_id: UUID,
        current_cert_pem: str,
        csr_pem: str,
        proof_signature_b64: str,
    ) -> Admitted:
        """
        Issue a fresh leaf certificate for an active node that proves possession of its current key.

        :param node_id: the agent's node identity.
        :param current_cert_pem: the agent's currently trusted leaf PEM matching ``node.certificate_sha256``.
        :param csr_pem: new CSR signed with the new (or same) key pair.
        :param proof_signature_b64: signature over ``sha256(csr_pem)`` under the current key.
        :raises AdmissionError: if the node is unknown/revoked or proofs do not validate.
        """
        issuer = self._require_issuer()
        parsed = parse_enrollment_csr(csr_pem)
        node = await self._nodes.lock(node_id)
        if node is None or node.revoked:
            raise AdmissionError("node cannot renew")

        ok = verify_possession_signature(
            cert_pem=current_cert_pem,
            expected_pin=node.certificate_sha256,
            payload=parsed.csr_sha256,
            signature_b64=proof_signature_b64,
        )
        if not ok:
            raise AdmissionError("renewal proof rejected")

        now = self._clock()
        _, names = names_for_endpoint(node.endpoint)
        issued = issuer.issue(node_id=node.id, parsed=parsed, names=names, now=now)

        node.certificate_sha256 = issued.leaf_sha256
        node.configuration_version += 1
        self._audit.management(
            ManagementAuditTarget(cluster_id=node.cluster_id, node_id=node.id),
            "node.certificate.renew",
            AuditContext(f"node:{node.id}", "agent.renew"),
            {"leaf_sha256": issued.leaf_sha256.hex(), "version": node.configuration_version},
        )
        return Admitted(
            node_id=node.id,
            cluster_id=node.cluster_id,
            agent_endpoint=node.endpoint,
            certificate_chain_pem=issued.chain_pem,
        )

    def _require_issuer(self) -> NodeIssuer:
        """
        Return the issuer.

        :raises AdmissionError: if enrollment is disabled.
        :return: The issuer.
        """
        if self._issuer is None:
            raise AdmissionError("enrollment is disabled")

        return self._issuer

    async def _describe(self, enrollment: Enrollment) -> InvitationView:
        """
        Derive an invitation's status.

        :param enrollment: the invitation.
        """
        if enrollment.csr_hash is None:
            return InvitationView.of(enrollment, self._unused_status(enrollment).value)

        node = await self._nodes.get(enrollment.node_id)
        if node is None:
            return InvitationView.of(enrollment, EnrollmentStatus.REVOKED.value)

        return InvitationView.of(enrollment, self._admitted_status(node).value)

    def _unused_status(self, enrollment: Enrollment) -> EnrollmentStatus:
        """
        Say whether an unredeemed invitation is usable, revoked or expired.

        :param enrollment: the invitation.
        """
        if enrollment.revoked:
            return EnrollmentStatus.REVOKED

        if enrollment.expires_at <= self._clock():
            return EnrollmentStatus.EXPIRED

        return EnrollmentStatus.READY

    def _admitted_status(self, node: Node) -> EnrollmentStatus:
        """
        Say how an admitted agent is doing, from its node.

        :param node: the node the invitation created.
        """
        degraded = bool(node.connection_error or node.host_error or node.hypervisor_error)
        state = status_of(NodeFreshness(node.revoked, node.last_seen_at, degraded), self._clock(), self._policy)
        return SHOWN_STATUSES.get(state, EnrollmentStatus.DEGRADED)

    async def _consume(
        self, issuer: NodeIssuer, enrollment: Enrollment, parsed: ParsedCsr, now: dt.datetime
    ) -> Admitted:
        """
        Admit the agent for the first time.

        :param issuer: signs the agent's certificate.
        :param enrollment: the locked invitation.
        :param parsed: the verified CSR.
        :param now: the current time.
        """
        _, names = agent_url_hosts(enrollment.agent_endpoint, kind=enrollment.kind)
        issued = issuer.issue(node_id=enrollment.node_id, parsed=parsed, names=names, now=now)

        enrollment.csr_hash = parsed.csr_sha256
        enrollment.public_key_hash = parsed.public_key_sha256

        enrollment.result = {"certificate_chain_pem": issued.chain_pem, "leaf_sha256": issued.leaf_sha256.hex()}
        await self._nodes.add(
            Node(
                id=enrollment.node_id,
                cluster_id=enrollment.cluster_id,
                name=enrollment.name,
                endpoint=enrollment.agent_endpoint,
                certificate_sha256=issued.leaf_sha256,
            )
        )
        self._record(enrollment, "enrollment.admit", AuditContext("agent", "bootstrap"))
        return admitted_result(enrollment, issued.chain_pem)

    async def _replay(self, enrollment: Enrollment, csr_sha256: bytes) -> Admitted:
        """
        Return the stored result to an agent that repeats its request.

        :param enrollment: the consumed, locked invitation.
        :param csr_sha256: the hash of the CSR now presented.
        :raises AdmissionError: if the CSR differs or the node was revoked.
        :return: The stored result to an agent that repeats its request.
        """
        node = await self._nodes.get(enrollment.node_id)
        rejected = csr_sha256 != enrollment.csr_hash or node is None or node.revoked
        if rejected:
            raise AdmissionError("consumed invitation")

        result = enrollment.result or {}
        return admitted_result(enrollment, str(result["certificate_chain_pem"]))

    async def _require_cluster(self, cluster_id: UUID) -> None:
        """
        Require the cluster to exist.

        :param cluster_id: the cluster.
        :raises ClusterNotFoundError: if it does not exist.
        """
        if await self._clusters.get(cluster_id) is None:
            raise ClusterNotFoundError(str(cluster_id))

    async def _require_quota(self, cluster_id: UUID, now: dt.datetime) -> None:
        """
        Refuse to create more than the maximum of unused invitations.

        :param cluster_id: the cluster.
        :param now: the current time.
        :raises InvitationQuotaError: if the quota is used up.
        """
        if await self._enrollments.count_unused(cluster_id, now) >= MAX_ACTIVE_INVITATIONS:
            raise InvitationQuotaError(str(cluster_id))

    async def _find(self, cluster_id: UUID, enrollment_id: UUID, *, lock: bool = False) -> Enrollment:
        """
        Load an invitation of a cluster.

        :param cluster_id: the cluster it must belong to.
        :param enrollment_id: the invitation.
        :param lock: whether to hold a row lock until the transaction ends.
        :raises EnrollmentNotFoundError: if it does not exist in that cluster.
        :return: An invitation of a cluster.
        """
        enrollment = await self._enrollments.find(cluster_id, enrollment_id, lock=lock)
        if enrollment is None:
            raise EnrollmentNotFoundError(str(enrollment_id))

        return enrollment

    def _record(self, enrollment: Enrollment, action: str, audit: AuditContext, **details: object) -> None:
        """
        Record a management event for an invitation.

        :param enrollment: the invitation.
        :param action: what happened.
        :param audit: actor and request correlation ID.

        :param details: extra facts.
        """
        admitted = action == "enrollment.admit"
        self._audit.management(
            ManagementAuditTarget(
                cluster_id=enrollment.cluster_id,
                node_id=enrollment.node_id if admitted else None,
                enrollment_id=enrollment.id,
            ),
            action,
            audit,
            dict(details),
        )
