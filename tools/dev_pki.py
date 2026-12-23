"""
Generate a throwaway CA, an agent server certificate and a backend client one.

Only for local development and tests; the certificates last 30 days.
"""

import datetime as dt
import ipaddress
import sys
from pathlib import Path
from typing import Final

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from pki_types import CertificateAuthority, LeafSubject

__all__ = ["generate"]

DEFAULT_OUTPUT: Final[str] = ".local/pki"
VALIDITY = dt.timedelta(days=30)
CLOCK_SKEW = dt.timedelta(minutes=1)
AGENT_NAMES: list[x509.GeneralName] = [x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.DNSName("localhost")]
BACKEND_NAMES: list[x509.GeneralName] = [x509.DNSName("backend")]


def generate(out: Path) -> None:
    """
    Write the development certificates and keys into ``out``.

    Each name gets a ``.crt`` and a ``.key`` file, all signed by ``ca``:

    - ``agent``: a server certificate for an agent provisioned by hand;
    - ``backend``: the client certificate the backend presents to agents;
    - ``enrollment``: the server certificate of the backend's enrollment listener;
    - ``issuer``: the intermediate that signs the certificates of enrolled agents.

    :param out: the directory to write to; it is created if missing.
    """
    out.mkdir(parents=True, exist_ok=True)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = _certificate_authority(ca_key)
    authority = CertificateAuthority(ca_key, ca)
    _write(out / "ca", ca_key, ca)

    leaves = (
        ("agent", ExtendedKeyUsageOID.SERVER_AUTH, AGENT_NAMES),
        ("backend", ExtendedKeyUsageOID.CLIENT_AUTH, BACKEND_NAMES),
        ("enrollment", ExtendedKeyUsageOID.SERVER_AUTH, AGENT_NAMES),
    )
    for name, usage, alternative_names in leaves:
        key = ec.generate_private_key(ec.SECP256R1())
        certificate = _leaf(LeafSubject(name, usage, alternative_names), key, authority)
        _write(out / name, key, certificate)

    issuer_key = ec.generate_private_key(ec.SECP256R1())
    _write(out / "issuer", issuer_key, _issuer(issuer_key, ca_key, ca))


def _issuer(
    key: ec.EllipticCurvePrivateKey, ca_key: ec.EllipticCurvePrivateKey, ca: x509.Certificate
) -> x509.Certificate:
    """
    Return an intermediate CA, limited to serverAuth, that the root signs.

    :param key: the intermediate's private key.
    :param ca_key: the root's private key, which signs.
    :param ca: the root certificate, which becomes the issuer.
    :return: An intermediate CA, limited to serverAuth, that the root signs.
    """
    usage = x509.KeyUsage(
        digital_signature=True,
        key_cert_sign=True,
        crl_sign=True,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        encipher_only=False,
        decipher_only=False,
    )
    authority = x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key())
    key_identifier = x509.SubjectKeyIdentifier.from_public_key(key.public_key())

    return (
        _builder("virtbyte-dev-issuer", key.public_key())
        .issuer_name(ca.subject)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(usage, critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(key_identifier, critical=False)
        .add_extension(authority, critical=False)
        .sign(ca_key, hashes.SHA256())
    )


def _certificate_authority(key: ec.EllipticCurvePrivateKey) -> x509.Certificate:
    """
    Return a self-signed CA certificate for ``key``.

    :param key: the CA's private key.
    :return: A self-signed CA certificate for ``key``.
    """
    # Python 3.14 verifies strictly: a CA needs key usage and a key identifier.
    key_usage = x509.KeyUsage(
        digital_signature=True,
        key_cert_sign=True,
        crl_sign=True,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        encipher_only=False,
        decipher_only=False,
    )
    key_identifier = x509.SubjectKeyIdentifier.from_public_key(key.public_key())

    return (
        _builder("virtbyte-dev-ca", key.public_key())
        .issuer_name(_name("virtbyte-dev-ca"))
        .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
        .add_extension(key_usage, critical=True)
        .add_extension(key_identifier, critical=False)
        .sign(key, hashes.SHA256())
    )


def _leaf(subject: LeafSubject, key: ec.EllipticCurvePrivateKey, ca: CertificateAuthority) -> x509.Certificate:
    """
    Return a development certificate signed by the CA.

    :param subject: name, SANs and extended key usage.
    :param key: private key the certificate is for.
    :param ca: issuing certification authority.
    :return: A development certificate signed by the CA.
    """
    authority = x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.key.public_key())

    return (
        _builder(subject.name, key.public_key())
        .issuer_name(ca.certificate.subject)
        .add_extension(x509.SubjectAlternativeName(subject.alternative_names), critical=False)
        .add_extension(x509.ExtendedKeyUsage([subject.usage]), critical=False)
        .add_extension(authority, critical=False)
        .sign(ca.key, hashes.SHA256())
    )


def _builder(common_name: str, public_key: ec.EllipticCurvePublicKey) -> x509.CertificateBuilder:
    """
    Return a builder with the subject, key, serial number and validity set.

    :param common_name: the subject's common name.
    :param public_key: the key the certificate is for.
    :return: A builder with the subject, key, serial number and validity set.
    """
    now = dt.datetime.now(dt.UTC)

    return (
        x509.CertificateBuilder()
        .subject_name(_name(common_name))
        .public_key(public_key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - CLOCK_SKEW)
        .not_valid_after(now + VALIDITY)
    )


def _name(common_name: str) -> x509.Name:
    """
    Return a distinguished name that has only a common name.

    :param common_name: the common name.
    :return: A distinguished name that has only a common name.
    """
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def _write(stem: Path, key: ec.EllipticCurvePrivateKey, certificate: x509.Certificate) -> None:
    """
    Write ``<stem>.key`` and ``<stem>.crt`` as PEM.

    :param stem: the path without extension.
    :param key: the private key.
    :param certificate: the certificate.
    """
    private_key = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    stem.with_suffix(".key").write_bytes(private_key)
    stem.with_suffix(".crt").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))


if __name__ == "__main__":
    generate(Path(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_OUTPUT))
