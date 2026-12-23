"""
Certificate subject and signing authority values used by the PKI tools.
"""

from dataclasses import dataclass, field

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ObjectIdentifier

__all__ = ["CertificateAuthority", "LeafSubject"]


@dataclass(frozen=True, slots=True)
class CertificateAuthority:
    """
    CA certificate and corresponding private signing key.
    """

    key: ec.EllipticCurvePrivateKey = field(repr=False)
    certificate: x509.Certificate


@dataclass(frozen=True, slots=True)
class LeafSubject:
    """
    Leaf certificate common name, intended extended usage, and SANs.
    """

    name: str
    usage: ObjectIdentifier
    alternative_names: list[x509.GeneralName]
