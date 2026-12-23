"""
Redeeming an invitation: the rules that make enrollment safe to retry.
"""

import asyncio
from datetime import timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from harness import LocalBackend
from sqlalchemy import func, select

from virtbyte_backend.dependencies import get_bootstrap_endpoints
from virtbyte_backend.domain.bootstrap import EnrollmentTarget
from virtbyte_backend.domain.operation_context import AuditContext
from virtbyte_backend.errors import AdmissionError, EnrollmentError
from virtbyte_backend.models import DEFAULT_CLUSTER_ID, ManagementAudit, Node
from virtbyte_backend.schemas.enrollment import InvitationCreate
from virtbyte_backend.schemas.pagination import ForwardPageParams
from virtbyte_backend.services.enrollment import EnrollmentService, EnrollmentStatus


def new_csr() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    request = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "a")]))
        .sign(key, hashes.SHA256())
    )
    return request.public_bytes(serialization.Encoding.PEM).decode()


async def invite(local: LocalBackend, name: str = "n1") -> tuple[EnrollmentService, str]:
    service = local.services.enrollment
    created = await service.create_invitation(
        DEFAULT_CLUSTER_ID,
        InvitationCreate(name=name, kind="local", agent_url="https://127.0.0.1:8443"),
        audit=AuditContext("test", "r"),
        target=EnrollmentTarget(get_bootstrap_endpoints(local.app.state.settings), local.app.state.enrollment_pin),
    )
    return service, created.token


async def test_admission_creates_the_node_and_pins_its_certificate(local: LocalBackend) -> None:
    service, token = await invite(local)

    admitted = await service.admit(token, new_csr())

    async with local.services.database.transaction() as session:
        node = await session.get(Node, admitted.node_id)
    assert node is not None
    leaf = x509.load_pem_x509_certificate(admitted.certificate_chain_pem.encode())
    assert node.certificate_sha256 == leaf.fingerprint(hashes.SHA256())
    assert node.endpoint == "https://127.0.0.1:8443"
    assert node.cluster_id == DEFAULT_CLUSTER_ID


async def test_a_retry_with_the_same_request_returns_the_same_certificate(local: LocalBackend) -> None:
    service, token = await invite(local)
    csr = new_csr()

    first = await service.admit(token, csr)
    second = await service.admit(token, csr)

    assert first.certificate_chain_pem == second.certificate_chain_pem
    assert first.node_id == second.node_id


async def test_a_consumed_token_cannot_admit_another_key(local: LocalBackend) -> None:
    service, token = await invite(local)
    await service.admit(token, new_csr())

    with pytest.raises(AdmissionError):
        await service.admit(token, new_csr())


async def test_an_expired_invitation_is_refused(local: LocalBackend) -> None:
    service, token = await invite(local)
    local.clock.advance(timedelta(minutes=16))

    with pytest.raises(AdmissionError):
        await service.admit(token, new_csr())


async def test_a_consumed_invitation_still_recovers_after_it_would_have_expired(local: LocalBackend) -> None:
    service, token = await invite(local)
    csr = new_csr()
    first = await service.admit(token, csr)
    local.clock.advance(timedelta(hours=2))

    again = await service.admit(token, csr)

    assert again.certificate_chain_pem == first.certificate_chain_pem


async def test_a_revoked_invitation_is_refused(local: LocalBackend) -> None:
    service, token = await invite(local)
    [record] = (await service.list_invitations(DEFAULT_CLUSTER_ID, page=ForwardPageParams(limit=10))).items
    await service.revoke_invitation(DEFAULT_CLUSTER_ID, record.id, audit=AuditContext("t", "r"))

    with pytest.raises(AdmissionError):
        await service.admit(token, new_csr())


async def test_a_revoked_node_cannot_recover_through_its_old_enrollment(local: LocalBackend) -> None:
    service, token = await invite(local)
    csr = new_csr()
    admitted = await service.admit(token, csr)
    await local.services.nodes.revoke(admitted.node_id, audit=AuditContext("t", "r"))

    with pytest.raises(AdmissionError):
        await service.admit(token, csr)


async def test_an_unknown_token_and_a_bad_csr_are_refused(local: LocalBackend) -> None:
    service, token = await invite(local)

    with pytest.raises(AdmissionError):
        await service.admit("nope" * 11, new_csr())
    with pytest.raises(AdmissionError):
        await service.admit(token, "garbage")


async def test_concurrent_admissions_with_different_keys_admit_exactly_one(local: LocalBackend) -> None:
    service, token = await invite(local)

    results = await asyncio.gather(*(service.admit(token, new_csr()) for _ in range(8)), return_exceptions=True)

    admitted = [r for r in results if not isinstance(r, BaseException)]
    assert len(admitted) == 1
    async with local.services.database.transaction() as session:
        count = await session.scalar(select(func.count()).select_from(Node))
    assert count == 1


async def test_a_consumed_invitation_cannot_be_revoked(local: LocalBackend) -> None:
    service, token = await invite(local)
    await service.admit(token, new_csr())
    [record] = (await service.list_invitations(DEFAULT_CLUSTER_ID, page=ForwardPageParams(limit=10))).items

    with pytest.raises(EnrollmentError, match="revoke the node"):
        await service.revoke_invitation(DEFAULT_CLUSTER_ID, record.id, audit=AuditContext("t", "r"))


async def test_the_status_follows_the_node(local: LocalBackend) -> None:
    service, token = await invite(local)
    admitted = await service.admit(token, new_csr())

    [waiting] = (await service.list_invitations(DEFAULT_CLUSTER_ID, page=ForwardPageParams(limit=10))).items
    await local.services.nodes.revoke(admitted.node_id, audit=AuditContext("t", "r"))
    [revoked] = (await service.list_invitations(DEFAULT_CLUSTER_ID, page=ForwardPageParams(limit=10))).items

    assert waiting.status == EnrollmentStatus.AWAITING_REPORT
    assert revoked.status == EnrollmentStatus.REVOKED


async def test_admission_is_audited_without_secrets(local: LocalBackend) -> None:
    service, token = await invite(local)
    await service.admit(token, new_csr())

    async with local.services.database.transaction() as session:
        events = (await session.scalars(select(ManagementAudit))).all()
    assert sorted(e.action for e in events) == ["enrollment.admit", "enrollment.create"]
    assert token not in str([e.details for e in events])


async def test_a_disabled_service_refuses_admission(database_url: str) -> None:
    from harness import local_settings, running_local_backend

    async with running_local_backend(local_settings(database_url)) as backend:
        with pytest.raises(AdmissionError):
            await backend.services.enrollment.admit("a" * 43, new_csr())
