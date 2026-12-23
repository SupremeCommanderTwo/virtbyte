"""
Bootstrap a production Virtbyte PKI hierarchy and application signing secrets.

Creates an offline root CA (``node-ca``), an intermediate enrollment issuer
(``issuer``), the backend mTLS client certificate (``backend``), the enrollment
listener certificate (``enrollment``), ``agent-client-ca.crt``, ``metrics.token``,
and optional random ``.env`` secrets. Existing files are never overwritten unless
``--force`` is given.
"""

import argparse
import datetime as dt
import ipaddress
import secrets
import tempfile
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from pki_types import CertificateAuthority, LeafSubject

__all__ = ["BootstrapOptions", "CertificateValidity", "bootstrap"]

CLOCK_SKEW = dt.timedelta(minutes=5)
DEFAULT_CA_DAYS: Final[int] = 3650
DEFAULT_ISSUER_DAYS: Final[int] = 1825
DEFAULT_LEAF_DAYS: Final[int] = 730


@dataclass(frozen=True, slots=True)
class CertificateValidity:
    """
    Validity periods in days for the root, issuer and leaf certificates.
    """

    ca_days: int = DEFAULT_CA_DAYS
    issuer_days: int = DEFAULT_ISSUER_DAYS
    leaf_days: int = DEFAULT_LEAF_DAYS


@dataclass(frozen=True, slots=True)
class BootstrapOptions:
    """
    Certificate SANs, validity and explicit publication options.
    """

    enrollment_hosts: list[str]
    validity: CertificateValidity = CertificateValidity()
    force: bool = False
    secrets_out: Path | None = None


def bootstrap(out: Path, options: BootstrapOptions) -> str:
    """
    Write production PKI material into out and return the enrollment pin.

    :param out: destination directory for certificates, keys and metrics token.
    :param options: certificate settings and publication options.
    :return: pin of the enrollment certificate.
    :raises FileExistsError: if artifacts exist and replacement was not requested.
    """
    files: dict[Path, bytes] = {}
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_cert = _root_ca("virtbyte-node-ca", ca_key, days=options.validity.ca_days)
    authority = CertificateAuthority(ca_key, ca_cert)

    _add_pair(files, out / "node-ca", ca_key, ca_cert)
    files[out / "agent-client-ca.crt"] = ca_cert.public_bytes(serialization.Encoding.PEM)

    issuer_key = ec.generate_private_key(ec.SECP256R1())
    issuer_cert = _intermediate_ca("virtbyte-node-issuer", issuer_key, authority, days=options.validity.issuer_days)
    _add_pair(files, out / "issuer", issuer_key, issuer_cert)

    backend_key = ec.generate_private_key(ec.SECP256R1())
    backend_names: list[x509.GeneralName] = [x509.DNSName("backend"), x509.DNSName("virtbyte-backend")]
    backend_cert = _leaf_cert(
        LeafSubject("virtbyte-backend", ExtendedKeyUsageOID.CLIENT_AUTH, backend_names),
        backend_key,
        authority,
        days=options.validity.leaf_days,
    )
    _add_pair(files, out / "backend", backend_key, backend_cert)

    enroll_key = ec.generate_private_key(ec.SECP256R1())
    enroll_names = _parse_san_hosts(options.enrollment_hosts)
    enroll_cert = _leaf_cert(
        LeafSubject("virtbyte-enrollment", ExtendedKeyUsageOID.SERVER_AUTH, enroll_names),
        enroll_key,
        authority,
        days=options.validity.leaf_days,
    )
    _add_pair(files, out / "enrollment", enroll_key, enroll_cert)

    pin = "sha256:" + enroll_cert.fingerprint(hashes.SHA256()).hex()
    files[out / "enrollment.pin"] = f"{pin}\n".encode()
    files[out / "metrics.token"] = f"{secrets.token_hex(32)}\n".encode()
    if options.secrets_out is not None:
        files[_secret_target(options.secrets_out, out, files)] = _secrets_env()

    _publish(files, out, force=options.force, secrets_out=options.secrets_out)
    return pin


def main(argv: list[str] | None = None) -> int:
    """
    CLI entry point for production PKI and secret bootstrap.

    :param argv: optional argument list overriding ``sys.argv``.
    :return: zero exit code on success.
    """
    parser = argparse.ArgumentParser(description="Bootstrap Virtbyte production PKI and secrets.")
    parser.add_argument("--out", type=Path, default=Path("pki"), help="Output directory for PKI files.")
    parser.add_argument(
        "--enrollment-host",
        action="append",
        dest="enrollment_hosts",
        default=[],
        help="DNS name or IP SAN for enrollment.crt (repeatable; always includes 127.0.0.1 and localhost).",
    )
    parser.add_argument("--ca-days", type=int, default=DEFAULT_CA_DAYS, help="Root CA validity in days.")
    parser.add_argument(
        "--issuer-days", type=int, default=DEFAULT_ISSUER_DAYS, help="Intermediate CA validity in days."
    )

    parser.add_argument("--leaf-days", type=int, default=DEFAULT_LEAF_DAYS, help="Leaf cert validity in days.")
    parser.add_argument("--secrets-out", type=Path, default=None, help="Optional .env file for random app secrets.")
    parser.add_argument("--force", action="store_true", help="Overwrite existing PKI/secret files.")
    args = parser.parse_args(argv)

    options = BootstrapOptions(
        enrollment_hosts=args.enrollment_hosts,
        validity=CertificateValidity(args.ca_days, args.issuer_days, args.leaf_days),
        force=args.force,
        secrets_out=args.secrets_out,
    )
    pin = bootstrap(args.out, options)

    print(f"PKI written to {args.out}")
    print(f"Enrollment pin: {pin}")
    print(f"IMPORTANT: Move {args.out / 'node-ca.key'} offline after provisioning.")
    return 0


def _secret_target(path: Path, out: Path, files: dict[Path, bytes]) -> Path:
    """
    Reject destinations that collide with PKI files or their directories.

    :param path: requested secret path.
    :param out: PKI directory.
    :param files: pending PKI outputs.
    """
    target = path.resolve()
    root = out.resolve()
    if target == root or target in root.parents:
        raise ValueError("the secrets path is a PKI directory")
    for artifact in files:
        resolved = artifact.resolve()
        if resolved == target or resolved in target.parents:
            raise ValueError("the secrets path conflicts with a PKI artifact")
    return path


def _publish(files: dict[Path, bytes], out: Path, *, force: bool, secrets_out: Path | None) -> None:
    """
    Stage all outputs privately and publish each with atomic no-clobber or replacement semantics.

    :param files: target paths and serialized artifacts.
    :param out: PKI directory.
    :param force: replace existing regular files.
    :param secrets_out: optional private application credentials file.
    """
    for path in files:
        if path.is_symlink() or (path.exists() and (not force or not path.is_file())):
            raise FileExistsError(f"{path} already exists")

    out.mkdir(mode=0o750, parents=True, exist_ok=True)
    with ExitStack() as cleanup:
        staged = _stage_files(files, cleanup, secrets_out)
        _publish_staged(staged, force=force)


def _stage_files(files: dict[Path, bytes], cleanup: ExitStack, secrets_out: Path | None) -> dict[Path, Path]:
    """
    Write every artifact to a private temporary file before publication.

    :param files: target paths and serialized artifacts.
    :param cleanup: stack removing temporary files on exit.
    :param secrets_out: optional private application credentials file.
    """
    staged: dict[Path, Path] = {}
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temp = Path(handle.name)
            cleanup.callback(temp.unlink, missing_ok=True)
            handle.write(content)

        if path != secrets_out and (path.suffix == ".crt" or path.name == "enrollment.pin"):
            temp.chmod(0o644)

        staged[path] = temp

    return staged


def _publish_staged(staged: dict[Path, Path], *, force: bool) -> None:
    """
    Publish staged artifacts with atomic replacement or no-clobber rollback.

    :param staged: target paths and corresponding staged files.
    :param force: replace existing regular files.
    """
    with ExitStack() as rollback:
        for path, temp in staged.items():
            if force:
                temp.replace(path)
            else:
                path.hardlink_to(temp)
                rollback.callback(path.unlink, missing_ok=True)

        rollback.pop_all()


def _parse_san_hosts(hosts: list[str]) -> list[x509.GeneralName]:
    """
    Build SAN entries including loopback defaults and operator-supplied hosts.

    :param hosts: DNS hostnames or IP strings.
    :return: SAN entries including loopback defaults and operator-supplied hosts.
    """
    names: list[x509.GeneralName] = [
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        x509.DNSName("localhost"),
    ]
    seen = {"127.0.0.1", "localhost"}
    for raw in hosts:
        host = raw.strip()
        if not host or host in seen:
            continue

        seen.add(host)
        names.append(_general_name(host))

    return names


def _general_name(host: str) -> x509.GeneralName:
    """
    Convert ``host`` into an ``IPAddress`` or ``DNSName`` SAN extension entry.

    :param host: hostname or IP literal.
    """
    try:
        return x509.IPAddress(ipaddress.ip_address(host))
    except ValueError:
        return x509.DNSName(host)


def _root_ca(common_name: str, key: ec.EllipticCurvePrivateKey, *, days: int) -> x509.Certificate:
    """
    Create a self-signed root CA certificate.

    :param common_name: certificate CN.
    :param key: ECDSA private key signing the CA.
    :param days: certificate lifetime in days.
    """
    key_usage = _ca_key_usage()
    key_id = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    return (
        _builder(common_name, key.public_key(), days=days)
        .issuer_name(_subject_name(common_name))
        .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
        .add_extension(key_usage, critical=True)
        .add_extension(key_id, critical=False)
        .sign(key, hashes.SHA256())
    )


def _intermediate_ca(
    common_name: str, key: ec.EllipticCurvePrivateKey, ca: CertificateAuthority, *, days: int
) -> x509.Certificate:
    """
    Create a pathlen=0 intermediate CA for issuing enrolled agent certificates.

    :param common_name: intermediate CN.
    :param key: intermediate ECDSA private key.
    :param ca: root signing authority.
    :param days: certificate lifetime in days.
    """
    authority = x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.key.public_key())
    key_id = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    return (
        _builder(common_name, key.public_key(), days=days)
        .issuer_name(ca.certificate.subject)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(_ca_key_usage(), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(key_id, critical=False)
        .add_extension(authority, critical=False)
        .sign(ca.key, hashes.SHA256())
    )


def _leaf_cert(
    subject: LeafSubject, key: ec.EllipticCurvePrivateKey, ca: CertificateAuthority, *, days: int
) -> x509.Certificate:
    """
    Sign a server or client leaf certificate with SANs and EKU.

    :param subject: name, SANs and extended key usage.
    :param key: leaf ECDSA private key.
    :param ca: issuing certification authority.
    :param days: certificate lifetime in days.
    """
    authority = x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.key.public_key())
    return (
        _builder(subject.name, key.public_key(), days=days)
        .issuer_name(ca.certificate.subject)
        .add_extension(x509.SubjectAlternativeName(subject.alternative_names), critical=False)
        .add_extension(x509.ExtendedKeyUsage([subject.usage]), critical=False)
        .add_extension(authority, critical=False)
        .sign(ca.key, hashes.SHA256())
    )


def _ca_key_usage() -> x509.KeyUsage:
    """
    Return standard X.509 KeyUsage flags for CA certificates.

    :return: Standard X.509 KeyUsage flags for CA certificates.
    """
    return x509.KeyUsage(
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


def _builder(common_name: str, public_key: ec.EllipticCurvePublicKey, *, days: int) -> x509.CertificateBuilder:
    """
    Initialize an X.509 certificate builder with subject, public key, and validity window.

    :param common_name: subject CN.
    :param public_key: subject public key.
    :param days: validity duration in days.
    """
    now = dt.datetime.now(dt.UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(_subject_name(common_name))
        .public_key(public_key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - CLOCK_SKEW)
        .not_valid_after(now + dt.timedelta(days=days))
    )


def _subject_name(common_name: str) -> x509.Name:
    """
    Build an X.509 Name with a single Common Name attribute.

    :param common_name: CN string.
    :return: An X.509 Name with a single Common Name attribute.
    """
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def _add_pair(
    files: dict[Path, bytes], stem: Path, key: ec.EllipticCurvePrivateKey, certificate: x509.Certificate
) -> None:
    """
    Write ``<stem>.key`` (0600) and ``<stem>.crt`` (0644) as PEM files.

    :param files: outputs being staged.
    :param stem: file path prefix without extension.
    :param key: ECDSA private key.
    :param certificate: signed X.509 certificate.
    """
    private_bytes = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    files[stem.with_suffix(".key")] = private_bytes
    files[stem.with_suffix(".crt")] = certificate.public_bytes(serialization.Encoding.PEM)


def _secrets_env() -> bytes:
    """
    Serialize fresh application credentials for the dotenv file.
    """
    lines = (
        f"POSTGRES_PASSWORD={secrets.token_hex(24)}\n"
        f"VIRTBYTE_CSRF_SECRET={secrets.token_hex(32)}\n"
        f"VIRTBYTE_CONSOLE_SECRET={secrets.token_hex(32)}\n"
        f"VIRTBYTE_BACKUP_ENCRYPTION_KEY={secrets.token_hex(32)}\n"
    )
    return lines.encode()


if __name__ == "__main__":
    raise SystemExit(main())
