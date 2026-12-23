"""
The restricted CA that signs agent certificates, and the CSRs it accepts.
"""

import base64
import binascii
import datetime as dt
import hashlib
import ipaddress
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit
from uuid import UUID

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.hazmat.primitives.asymmetric.types import CertificateIssuerPrivateKeyTypes, PublicKeyTypes
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from virtbyte_backend.settings import is_loopback_host
from virtbyte_contracts import VirtbyteError

__all__ = [
    "InvalidAgentUrlError",
    "InvalidCsrError",
    "IssuedCertificate",
    "IssuerError",
    "NodeIssuer",
    "ParsedCsr",
    "agent_url_hosts",
    "node_uri",
    "parse_certificate_fingerprint",
    "parse_csr",
    "verify_possession_signature",
]

LEAF_LIFETIME = dt.timedelta(days=30)
CLOCK_SKEW = dt.timedelta(minutes=1)
MIN_ISSUER_REMAINING = dt.timedelta(hours=1)
MAX_CSR_BYTES: Final[int] = 8192
UNROUTABLE_HOSTS: Final[frozenset[str]] = frozenset({"0.0.0.0", "::", "[::]"})  # noqa: S104


class IssuerError(VirtbyteError):
    """
    The issuer certificate or key is unusable, so enrollment must not start.
    """


class InvalidCsrError(VirtbyteError):
    """
    A certificate signing request was malformed, unsigned or of a refused type.
    """


class InvalidAgentUrlError(VirtbyteError):
    """
    An agent URL is not a plain HTTPS origin the backend can safely call.
    """


@dataclass(frozen=True, slots=True)
class ParsedCsr:
    """
    A verified CSR reduced to what the backend uses of it.
    """

    public_key: ec.EllipticCurvePublicKey | ed25519.Ed25519PublicKey
    csr_sha256: bytes
    public_key_sha256: bytes


@dataclass(frozen=True, slots=True)
class IssuedCertificate:
    """
    A leaf certificate and the chain the agent serves.
    """

    chain_pem: str
    leaf_sha256: bytes


def node_uri(node_id: UUID) -> str:
    """
    Return the URI that names a node inside its certificate.

    :param node_id: the node.
    :return: The URI that names a node inside its certificate.
    """
    return f"urn:virtbyte:node:{node_id}"


def agent_url_hosts(url: str, *, kind: str) -> tuple[str, list[x509.GeneralName]]:
    """
    Validate an agent URL and return its normalized origin and certificate names.

    :param url: the URL the backend will call, for example ``https://host:8443``.
    :param kind: ``local`` (must be loopback) or ``remote`` (must not be).
    :raises InvalidAgentUrlError: if the URL is not a bare HTTPS origin, is a wildcard
        destination, or does not match the kind.
    """
    parts = urlsplit(url)
    host = parts.hostname
    plain = not (parts.username or parts.password or parts.query or parts.fragment)
    invalid_url = parts.scheme != "https" or not host or not plain or parts.path not in ("", "/")
    if invalid_url or host is None:
        raise InvalidAgentUrlError("agent URL must be a bare https origin")

    if host in UNROUTABLE_HOSTS:
        raise InvalidAgentUrlError("agent URL must name a reachable host")

    if is_loopback_host(host) != (kind == "local"):
        raise InvalidAgentUrlError(f"a {kind} agent URL must be {'loopback' if kind == 'local' else 'non-loopback'}")

    port = f":{parts.port}" if parts.port else ""
    shown = f"[{host}]" if ":" in host else host
    return f"https://{shown}{port}", [_general_name(host)]


def parse_csr(pem: str) -> ParsedCsr:
    """
    Verify a CSR's proof of possession and key type.

    The requested subject and extensions are ignored; only the key is used.

    :param pem: the PEM text of the request.
    :raises InvalidCsrError: if it is too large, malformed, unsigned or has another key
        type than ECDSA P-256 or Ed25519.
    """
    if len(pem) > MAX_CSR_BYTES:
        raise InvalidCsrError("CSR is too large")

    try:
        csr = x509.load_pem_x509_csr(pem.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as error:
        raise InvalidCsrError("CSR is malformed") from error

    if not csr.is_signature_valid:
        raise InvalidCsrError("CSR proof of possession is invalid")

    key = csr.public_key()
    if isinstance(key, ec.EllipticCurvePublicKey) and key.curve.name != "secp256r1":
        raise InvalidCsrError("only the P-256 curve is accepted")

    if not isinstance(key, ec.EllipticCurvePublicKey | ed25519.Ed25519PublicKey):
        raise InvalidCsrError("only ECDSA P-256 and Ed25519 keys are accepted")

    spki = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return ParsedCsr(
        public_key=key,
        csr_sha256=hashlib.sha256(csr.public_bytes(serialization.Encoding.DER)).digest(),
        public_key_sha256=hashlib.sha256(spki).digest(),
    )


def parse_certificate_fingerprint(
    *, certificate_pem: str | None = None, certificate_sha256: str | None = None
) -> bytes:
    """
    Extract a 32-byte SHA-256 certificate pin from either a PEM certificate or a hex digest.

    :param certificate_pem: X.509 PEM certificate text.
    :param certificate_sha256: optional ``sha256:<hex>`` or raw 64-character hex digest.
    :raises InvalidCsrError: if neither or invalid material is supplied.
    """
    if bool(certificate_pem) == bool(certificate_sha256):
        raise InvalidCsrError("provide either certificate_pem or certificate_sha256")

    if certificate_pem is not None:
        try:
            cert = x509.load_pem_x509_certificate(certificate_pem.encode("ascii"))
        except (ValueError, UnicodeEncodeError) as error:
            raise InvalidCsrError("certificate PEM is malformed") from error

        return cert.fingerprint(hashes.SHA256())

    if certificate_sha256 is None:
        raise ValueError("either certificate_pem or certificate_sha256 is required")

    raw = certificate_sha256.removeprefix("sha256:").strip().lower()
    if len(raw) != 64:
        raise InvalidCsrError("certificate SHA-256 must be 64 hex characters")

    try:
        return bytes.fromhex(raw)
    except ValueError as error:
        raise InvalidCsrError("certificate SHA-256 is not valid hex") from error


def verify_possession_signature(*, cert_pem: str, expected_pin: bytes, payload: bytes, signature_b64: str) -> bool:
    """
    Verify that a certificate matches ``expected_pin`` and its public key signed ``payload``.

    :param cert_pem: current leaf X.509 certificate in PEM form.
    :param expected_pin: pinned SHA-256 digest recorded on the node row.
    :param payload: bytes covered by the signature.
    :param signature_b64: base64-encoded signature produced with the current leaf key.
    """
    try:
        cert = x509.load_pem_x509_certificate(cert_pem.encode("ascii"))
        signature = base64.b64decode(signature_b64, validate=True)
    except ValueError, UnicodeEncodeError, binascii.Error:
        return False

    if cert.fingerprint(hashes.SHA256()) != expected_pin:
        return False

    pub = cert.public_key()
    try:
        if isinstance(pub, ec.EllipticCurvePublicKey):
            pub.verify(signature, payload, ec.ECDSA(hashes.SHA256()))
            return True

        if isinstance(pub, ed25519.Ed25519PublicKey):
            pub.verify(signature, payload)
            return True
    except InvalidSignature:
        return False

    return False


class NodeIssuer:
    """
    Signs serverAuth certificates for admitted agents, and nothing else.
    """

    def __init__(self, certificate: x509.Certificate, key: CertificateIssuerPrivateKeyTypes) -> None:
        """
        Wrap an already validated issuer; use :meth:`load` to validate files.

        :param certificate: the issuing intermediate certificate.
        :param key: its private key.
        """
        self._certificate = certificate
        self._key = key

    @classmethod
    def load(cls, certificate_path: Path, key_path: Path, *, now: dt.datetime) -> NodeIssuer:
        """
        Read and validate the issuer.

        It must be currently valid, a non-root CA with ``pathlen:0`` and
        ``keyCertSign``, restricted to serverAuth, and match its private key.

        :param certificate_path: the PEM issuer certificate.
        :param key_path: the PEM private key.
        :param now: the current time.
        :raises IssuerError: if any requirement is not met.
        """
        try:
            certificate = x509.load_pem_x509_certificate(certificate_path.read_bytes())
            key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        except (OSError, ValueError, TypeError) as error:
            raise IssuerError(f"issuer files are unreadable: {error}") from error

        _require_issuer_shape(certificate, now)
        if not isinstance(key, ec.EllipticCurvePrivateKey | ed25519.Ed25519PrivateKey):
            raise IssuerError("issuer key type is not supported")

        if _public_der(key.public_key()) != _public_der(certificate.public_key()):
            raise IssuerError("issuer key does not match its certificate")

        return cls(certificate, key)

    def issue(
        self, *, node_id: UUID, parsed: ParsedCsr, names: list[x509.GeneralName], now: dt.datetime
    ) -> IssuedCertificate:
        """
        Issue the node's certificate.

        :param node_id: the identity assigned by the backend, never taken from the CSR.
        :param parsed: the verified request; only its key is used.
        :param names: the host names or addresses the agent will be reached at.
        :param now: the current time.
        :raises IssuerError: if the issuer is about to expire.
        """
        issuer_end = self._certificate.not_valid_after_utc
        if issuer_end - now < MIN_ISSUER_REMAINING:
            raise IssuerError("issuer certificate is about to expire")

        not_after = min(now + LEAF_LIFETIME, issuer_end)

        usage = x509.KeyUsage(
            digital_signature=True,
            content_commitment=False,
            key_encipherment=False,
            data_encipherment=False,
            key_agreement=False,
            key_cert_sign=False,
            crl_sign=False,
            encipher_only=False,
            decipher_only=False,
        )

        subject_names = [*names, x509.UniformResourceIdentifier(node_uri(node_id))]
        authority = x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(
            self._certificate.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
        )

        leaf = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"node-{node_id}")]))
            .issuer_name(self._certificate.subject)
            .public_key(parsed.public_key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - CLOCK_SKEW)
            .not_valid_after(not_after)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(usage, critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectAlternativeName(subject_names), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(parsed.public_key), critical=False)
            .add_extension(authority, critical=False)
            .sign(self._key, None if isinstance(self._key, ed25519.Ed25519PrivateKey) else hashes.SHA256())
        )
        leaf_pem = leaf.public_bytes(serialization.Encoding.PEM)
        issuer_pem = self._certificate.public_bytes(serialization.Encoding.PEM)
        return IssuedCertificate(
            chain_pem=(leaf_pem + issuer_pem).decode("ascii"), leaf_sha256=leaf.fingerprint(hashes.SHA256())
        )


def _require_issuer_shape(certificate: x509.Certificate, now: dt.datetime) -> None:
    """
    Check that a certificate is a restricted, currently valid intermediate CA.

    :param certificate: the candidate issuer.
    :param now: the current time.
    :raises IssuerError: if it is not.
    """
    if not certificate.not_valid_before_utc <= now <= certificate.not_valid_after_utc:
        raise IssuerError("issuer certificate is not currently valid")

    if certificate.issuer == certificate.subject:
        raise IssuerError("issuer must be an intermediate, not a self-signed root")

    try:
        constraints = certificate.extensions.get_extension_for_class(x509.BasicConstraints)
        usage = certificate.extensions.get_extension_for_class(x509.KeyUsage).value
        extended = certificate.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        certificate.extensions.get_extension_for_class(x509.SubjectKeyIdentifier)
    except x509.ExtensionNotFound as error:
        raise IssuerError(f"issuer lacks a required extension: {error}") from error

    valid_constraints = constraints.critical and constraints.value.ca and constraints.value.path_length == 0
    if not valid_constraints:
        raise IssuerError("issuer must be a critical CA:TRUE with pathlen:0")

    if not usage.key_cert_sign:
        raise IssuerError("issuer may not sign certificates")

    if list(extended) != [ExtendedKeyUsageOID.SERVER_AUTH]:
        raise IssuerError("issuer must be restricted to serverAuth")


def _public_der(key: PublicKeyTypes) -> bytes:
    """
    Return the DER form of a public key, for comparing keys.

    :param key: a cryptography public key.
    :return: The DER form of a public key, for comparing keys.
    """
    return key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def _general_name(host: str) -> x509.GeneralName:
    """
    Return the certificate name for a host: an IP address or a DNS name.

    :param host: the host from an agent URL.
    :return: The certificate name for a host: an IP address or a DNS name.
    """
    try:
        return x509.IPAddress(ipaddress.ip_address(host.strip("[]")))
    except ValueError:
        return x509.DNSName(host)
