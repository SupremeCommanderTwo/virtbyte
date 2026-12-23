"""
The issuer, CSR checks and agent URL rules.
"""

import datetime as dt
from pathlib import Path
from uuid import uuid4

import dev_pki
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from virtbyte_backend.security.issuer import (
    InvalidAgentUrlError,
    InvalidCsrError,
    IssuerError,
    NodeIssuer,
    agent_url_hosts,
    node_uri,
    parse_csr,
)


@pytest.fixture
def now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def csr_for(key: ec.EllipticCurvePrivateKey | ed25519.Ed25519PrivateKey) -> str:
    algorithm = None if isinstance(key, ed25519.Ed25519PrivateKey) else hashes.SHA256()
    request = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "evil-admin")]))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, algorithm)
    )
    return request.public_bytes(serialization.Encoding.PEM).decode()


@pytest.fixture
def pki(tmp_path: Path) -> Path:
    dev_pki.generate(tmp_path)
    return tmp_path


@pytest.fixture
def issuer(pki: Path, now: dt.datetime) -> NodeIssuer:
    return NodeIssuer.load(pki / "issuer.crt", pki / "issuer.key", now=now)


def test_a_certificate_is_issued_for_the_assigned_identity_only(issuer: NodeIssuer, now: dt.datetime) -> None:
    node_id = uuid4()
    parsed = parse_csr(csr_for(ec.generate_private_key(ec.SECP256R1())))
    _, names = agent_url_hosts("https://agent.example.com:8443", kind="remote")

    issued = issuer.issue(node_id=node_id, parsed=parsed, names=names, now=now)

    leaf = x509.load_pem_x509_certificate(issued.chain_pem.encode())
    assert leaf.subject.rfc4514_string() == f"CN=node-{node_id}"
    constraints = leaf.extensions.get_extension_for_class(x509.BasicConstraints).value
    assert constraints.ca is False
    extended = leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert list(extended) == [ExtendedKeyUsageOID.SERVER_AUTH]
    alternative = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName)
    assert alternative.value.get_values_for_type(x509.DNSName) == ["agent.example.com"]
    assert alternative.value.get_values_for_type(x509.UniformResourceIdentifier) == [node_uri(node_id)]
    assert leaf.not_valid_after_utc <= now + dt.timedelta(days=30)
    assert issued.leaf_sha256 == leaf.fingerprint(hashes.SHA256())


def test_the_chain_includes_the_issuer(issuer: NodeIssuer, now: dt.datetime) -> None:
    parsed = parse_csr(csr_for(ec.generate_private_key(ec.SECP256R1())))

    issued = issuer.issue(node_id=uuid4(), parsed=parsed, names=[], now=now)

    assert issued.chain_pem.count("BEGIN CERTIFICATE") == 2


def test_an_ed25519_request_is_accepted() -> None:
    parsed = parse_csr(csr_for(ed25519.Ed25519PrivateKey.generate()))

    assert len(parsed.csr_sha256) == 32
    assert len(parsed.public_key_sha256) == 32


@pytest.mark.parametrize("pem", [pytest.param("not a csr", id="garbage"), pytest.param("x" * 9000, id="oversized")])
def test_malformed_requests_are_refused(pem: str) -> None:
    with pytest.raises(InvalidCsrError):
        parse_csr(pem)


def test_an_rsa_key_is_refused() -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    request = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "x")]))
        .sign(key, hashes.SHA256())
    )

    with pytest.raises(InvalidCsrError, match="ECDSA P-256 and Ed25519"):
        parse_csr(request.public_bytes(serialization.Encoding.PEM).decode())


def test_another_curve_is_refused() -> None:
    with pytest.raises(InvalidCsrError, match="P-256"):
        parse_csr(csr_for(ec.generate_private_key(ec.SECP384R1())))


def test_a_tampered_request_fails_the_proof_of_possession() -> None:
    pem = csr_for(ec.generate_private_key(ec.SECP256R1()))
    request = x509.load_pem_x509_csr(pem.encode())
    der = bytearray(request.public_bytes(serialization.Encoding.DER))
    der[-5] ^= 0xFF

    tampered = serialization.Encoding.PEM
    broken = "-----BEGIN CERTIFICATE REQUEST-----\n"
    import base64

    broken += base64.encodebytes(bytes(der)).decode() + "-----END CERTIFICATE REQUEST-----\n"
    assert tampered is not None
    with pytest.raises(InvalidCsrError):
        parse_csr(broken)


def test_an_issuer_about_to_expire_refuses_to_issue(issuer: NodeIssuer, now: dt.datetime) -> None:
    parsed = parse_csr(csr_for(ec.generate_private_key(ec.SECP256R1())))
    far_future = now + dt.timedelta(days=29, hours=23, minutes=30)

    with pytest.raises(IssuerError, match="about to expire"):
        issuer.issue(node_id=uuid4(), parsed=parsed, names=[], now=far_future)


def test_the_leaf_never_outlives_the_issuer(pki: Path, now: dt.datetime) -> None:
    loaded = NodeIssuer.load(pki / "issuer.crt", pki / "issuer.key", now=now)
    parsed = parse_csr(csr_for(ec.generate_private_key(ec.SECP256R1())))
    near_end = now + dt.timedelta(days=29)

    issued = loaded.issue(node_id=uuid4(), parsed=parsed, names=[], now=near_end)

    leaf = x509.load_pem_x509_certificate(issued.chain_pem.encode())
    issuer_certificate = x509.load_pem_x509_certificate((pki / "issuer.crt").read_bytes())
    assert leaf.not_valid_after_utc <= issuer_certificate.not_valid_after_utc


@pytest.mark.parametrize(
    ("certificate", "message"),
    [
        ("ca.crt", "intermediate"),
        ("agent.crt", "required extension|CA:TRUE"),
        ("backend.crt", "required extension|CA:TRUE"),
    ],
)
def test_a_certificate_that_is_not_a_restricted_intermediate_is_refused(
    pki: Path, now: dt.datetime, certificate: str, message: str
) -> None:
    key = certificate.replace(".crt", ".key")

    with pytest.raises(IssuerError, match=message):
        NodeIssuer.load(pki / certificate, pki / key, now=now)


def test_an_issuer_with_the_wrong_key_is_refused(pki: Path, now: dt.datetime) -> None:
    with pytest.raises(IssuerError, match="does not match"):
        NodeIssuer.load(pki / "issuer.crt", pki / "agent.key", now=now)


def test_an_expired_issuer_is_refused(pki: Path, now: dt.datetime) -> None:
    later = now + dt.timedelta(days=60)

    with pytest.raises(IssuerError, match="not currently valid"):
        NodeIssuer.load(pki / "issuer.crt", pki / "issuer.key", now=later)


def test_missing_issuer_files_are_refused(tmp_path: Path, now: dt.datetime) -> None:
    with pytest.raises(IssuerError, match="unreadable"):
        NodeIssuer.load(tmp_path / "no.crt", tmp_path / "no.key", now=now)


@pytest.mark.parametrize(
    ("url", "kind", "origin"),
    [
        ("https://agent.example.com:8443", "remote", "https://agent.example.com:8443"),
        ("https://10.0.0.5", "remote", "https://10.0.0.5"),
        ("https://127.0.0.1:8443/", "local", "https://127.0.0.1:8443"),
        ("https://localhost:8443", "local", "https://localhost:8443"),
    ],
)
def test_valid_agent_urls_are_normalized(url: str, kind: str, origin: str) -> None:
    assert agent_url_hosts(url, kind=kind)[0] == origin


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        ("http://agent.example.com:8443", "remote"),
        ("https://user:pw@agent.example.com", "remote"),
        ("https://agent.example.com/path", "remote"),
        ("https://agent.example.com?x=1", "remote"),
        ("https://agent.example.com#frag", "remote"),
        ("https://0.0.0.0:8443", "remote"),
        ("https://localhost:8443", "remote"),
        ("https://agent.example.com", "local"),
        ("not a url", "remote"),
    ],
)
def test_unsafe_agent_urls_are_refused(url: str, kind: str) -> None:
    with pytest.raises(InvalidAgentUrlError):
        agent_url_hosts(url, kind=kind)
