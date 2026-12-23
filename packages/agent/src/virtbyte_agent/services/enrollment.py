"""
Enrolling this agent: generate a key, redeem an invitation, store the identity.
"""

import base64
import hashlib
import http
import http.client
import json
import ssl
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from virtbyte_agent.security.state import (
    CERTIFICATE_FILE,
    CLIENT_CA_FILE,
    CSR_FILE,
    KEY_FILE,
    MANIFEST_FILE,
    TARGET_FILE,
    StateError,
    locked_state,
    write_private,
)
from virtbyte_contracts import VirtbyteError

__all__ = ["EnrollmentFailedError", "Outcome", "enroll", "renew"]

ENROLL_PATH: Final[str] = "/agent/v1/enroll"
RENEW_PATH: Final[str] = "/agent/v1/renew"
REQUEST_TIMEOUT_SECONDS: Final[int] = 15
MAX_RESPONSE_BYTES: Final[int] = 64 * 1024
PIN_PREFIX: Final[str] = "sha256:"


class EnrollmentFailedError(VirtbyteError):
    """
    Enrollment did not complete; retry with the same state directory and token.
    """


@dataclass(frozen=True, slots=True)
class Outcome:
    """
    What a completed enrollment produced.
    """

    node_id: str
    cluster_id: str
    agent_endpoint: str


@dataclass(frozen=True, slots=True)
class BootstrapTarget:
    """
    Bootstrap HTTPS endpoint and expected server certificate pin.
    """

    endpoint: str
    pin: bytes


def enroll(*, endpoint: str, pin: str, state_dir: Path, token: str) -> Outcome:
    """
    Enroll this host, or resume an interrupted enrollment.

    The private key and CSR are stored before the request, so a retry presents the
    same request and recovers the same certificate even if the reply was lost.

    :param endpoint: the backend's enrollment URL, an HTTPS origin.
    :param pin: the ``sha256:<hex>`` fingerprint of the listener's certificate.
    :param state_dir: the private directory for the identity.
    :param token: the invitation token; it is never written to disk.
    :raises EnrollmentFailedError: if the listener, pin or reply is not acceptable.
    :raises StateError: if the state directory is unsafe or already enrolled.
    """
    expected_pin = _parse_pin(pin)
    with locked_state(state_dir) as directory:
        if (directory / MANIFEST_FILE).exists():
            raise StateError("this state directory is already enrolled")

        _record_target(directory, endpoint, pin)
        key = _load_or_create_key(directory)
        csr_pem = _load_or_create_csr(directory, key)
        reply = _redeem(endpoint, expected_pin, token, csr_pem)
        return _store(directory, key, reply)


def renew(*, endpoint: str, pin: str, state_dir: Path, rotate_key: bool = False) -> Outcome:
    """
    Renew an enrolled agent's leaf certificate using proof of key possession.

    :param endpoint: backend bootstrap/enrollment HTTPS origin.
    :param pin: expected ``sha256:<hex>`` pin of the server certificate.
    :param state_dir: enrolled private state directory.
    :param rotate_key: generate a new P-256 keypair for the replacement certificate.
    :raises EnrollmentFailedError: if renewal fails or is refused.
    :raises StateError: if the state directory is not enrolled or unsafe.
    """
    expected_pin = _parse_pin(pin)
    with locked_state(state_dir) as directory:
        return _renew_locked(directory, endpoint, expected_pin, rotate_key=rotate_key)


def _renew_locked(directory: Path, endpoint: str, expected_pin: bytes, *, rotate_key: bool) -> Outcome:
    """
    Prepare and publish renewal under the caller's exclusive identity lock.

    :param directory: locked identity directory.
    :param endpoint: pinned enrollment origin.
    :param expected_pin: expected server certificate digest.
    :param rotate_key: whether to replace the private key.
    """
    manifest_path = directory / MANIFEST_FILE
    cert_path = directory / CERTIFICATE_FILE
    if not manifest_path.exists() or not cert_path.exists():
        raise StateError("this state directory is not enrolled")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    current_key = _load_or_create_key(directory)
    current_cert_pem = cert_path.read_text(encoding="ascii")

    next_key = ec.generate_private_key(ec.SECP256R1()) if rotate_key else current_key
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "virtbyte-agent")]))
        .sign(next_key, hashes.SHA256())
    )
    csr_der = csr.public_bytes(serialization.Encoding.DER)
    csr_pem = csr.public_bytes(serialization.Encoding.PEM).decode("ascii")
    proof = current_key.sign(hashlib.sha256(csr_der).digest(), ec.ECDSA(hashes.SHA256()))

    reply = _post_bootstrap(
        BootstrapTarget(endpoint, expected_pin),
        RENEW_PATH,
        payload={
            "node_id": manifest["node_id"],
            "current_cert_pem": current_cert_pem,
            "csr_pem": csr_pem,
            "proof_signature_b64": base64.b64encode(proof).decode("ascii"),
        },
    )
    if rotate_key:
        write_private(
            directory / KEY_FILE,
            next_key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ),
        )
        write_private(directory / CSR_FILE, csr_pem.encode("ascii"))
    return _store(directory, next_key, reply)


def _record_target(directory: Path, endpoint: str, pin: str) -> None:
    """
    Remember where enrollment goes; a retry must go to the same place.

    :param directory: the state directory.
    :param endpoint: the enrollment URL.
    :param pin: the pinned fingerprint.
    :raises StateError: if an interrupted enrollment used another target.
    """
    target = {"endpoint": endpoint, "pin": pin}
    path = directory / TARGET_FILE
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != target:
            raise StateError("an interrupted enrollment used another endpoint or pin")
        return
    write_private(path, json.dumps(target).encode("utf-8"))


def _load_or_create_key(directory: Path) -> ec.EllipticCurvePrivateKey:
    """
    Return the agent's private key, creating it on first use.

    :param directory: the state directory.
    :raises StateError: if the stored key is not an ECDSA P-256 key.
    :return: The agent's private key, creating it on first use.
    """
    path = directory / KEY_FILE
    if not path.exists():
        key = ec.generate_private_key(ec.SECP256R1())
        write_private(
            path,
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ),
        )
        return key

    loaded = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(loaded, ec.EllipticCurvePrivateKey):
        raise StateError("stored key is not an ECDSA key")
    return loaded


def _load_or_create_csr(directory: Path, key: ec.EllipticCurvePrivateKey) -> str:
    """
    Return the stable CSR, creating it on first use.

    :param directory: the state directory.
    :param key: the agent's private key.
    :return: The stable CSR, creating it on first use.
    """
    path = directory / CSR_FILE
    if path.exists():
        return path.read_text(encoding="ascii")

    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "virtbyte-agent")]))
        .sign(key, hashes.SHA256())
    )
    pem = csr.public_bytes(serialization.Encoding.PEM)
    write_private(path, pem)
    return pem.decode("ascii")


def _redeem(endpoint: str, pin: bytes, token: str, csr_pem: str) -> dict[str, str]:
    """
    Send the CSR over a connection whose certificate is pinned.

    The pin is checked before the token leaves this process.

    :param endpoint: the enrollment URL.
    :param pin: the expected SHA-256 of the listener's certificate.
    :param token: the invitation token.
    :param csr_pem: the certificate signing request.
    :raises EnrollmentFailedError: if the pin differs, the request fails or the reply
        is malformed.
    """
    return _post_bootstrap(
        BootstrapTarget(endpoint, pin),
        ENROLL_PATH,
        payload={"csr_pem": csr_pem},
        headers={"Authorization": f"Bearer {token}"},
    )


def _post_bootstrap(
    target: BootstrapTarget, path: str, *, payload: dict[str, object], headers: dict[str, str] | None = None
) -> dict[str, str]:
    """
    POST JSON to the pinned bootstrap listener and decode the response.

    :param target: HTTPS server origin and mandatory certificate pin.
    :param path: target URL path.
    :param payload: JSON body object.
    :param headers: optional extra HTTP headers.
    :raises EnrollmentFailedError: on TLS pin mismatch, HTTP error or bad response.
    """
    parts = urlsplit(target.endpoint)
    if parts.scheme != "https" or not parts.hostname:
        raise EnrollmentFailedError("the enrollment endpoint must be an https URL")

    # Trust comes from the pin alone, so the usual CA and name checks are off.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE

    connection = http.client.HTTPSConnection(
        parts.hostname, parts.port or 443, timeout=REQUEST_TIMEOUT_SECONDS, context=context
    )
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    try:
        connection.connect()
        _require_pin(connection, target.pin)
        connection.request("POST", path, body=json.dumps(payload), headers=req_headers)
        response = connection.getresponse()
        body = response.read(MAX_RESPONSE_BYTES + 1)
    except (OSError, http.client.HTTPException) as error:
        raise EnrollmentFailedError(f"enrollment request failed: {error}") from error
    finally:
        connection.close()

    return _parse_reply(response.status, body)


def _require_pin(connection: http.client.HTTPSConnection, pin: bytes) -> None:
    """
    Check the listener's certificate before sending anything.

    :param connection: a connected connection.
    :param pin: the expected SHA-256 of the peer certificate.
    :raises EnrollmentFailedError: if it differs.
    """
    sock = connection.sock
    der = sock.getpeercert(binary_form=True) if isinstance(sock, ssl.SSLSocket) else None
    if der is None or hashlib.sha256(der).digest() != pin:
        raise EnrollmentFailedError("the server certificate does not match the pin")


def _parse_reply(status: int, body: bytes) -> dict[str, str]:
    """
    Decode the enrollment reply.

    :param status: the HTTP status.
    :param body: the response body, read up to one byte past the limit.
    :raises EnrollmentFailedError: if the invitation was refused or the reply is bad.
    """
    if status == http.HTTPStatus.FORBIDDEN:
        raise EnrollmentFailedError("the invitation was refused")
    if status != http.HTTPStatus.OK or len(body) > MAX_RESPONSE_BYTES:
        raise EnrollmentFailedError(f"unexpected enrollment reply (status {status})")
    try:
        reply = json.loads(body)
    except ValueError as error:
        raise EnrollmentFailedError("the enrollment reply is not JSON") from error

    required = ("node_id", "cluster_id", "agent_endpoint", "certificate_chain_pem", "client_ca_pem")
    if not isinstance(reply, dict) or not all(isinstance(reply.get(k), str) for k in required):
        raise EnrollmentFailedError("the enrollment reply is incomplete")
    return {name: reply[name] for name in required}


def _store(directory: Path, key: ec.EllipticCurvePrivateKey, reply: dict[str, str]) -> Outcome:
    """
    Verify the issued certificate is for our key, then write the identity.

    The manifest is written last, so its presence means the identity is complete.

    :param directory: the state directory.
    :param key: the agent's private key.
    :param reply: the decoded enrollment reply.
    :raises EnrollmentFailedError: if the certificate does not match our key.
    """
    leaf = x509.load_pem_x509_certificate(reply["certificate_chain_pem"].encode("ascii"))
    ours = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    theirs = leaf.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if ours != theirs:
        raise EnrollmentFailedError("the issued certificate is for another key")

    write_private(directory / CERTIFICATE_FILE, reply["certificate_chain_pem"].encode("ascii"))
    write_private(directory / CLIENT_CA_FILE, reply["client_ca_pem"].encode("ascii"))

    outcome = Outcome(reply["node_id"], reply["cluster_id"], reply["agent_endpoint"])
    manifest = {"node_id": outcome.node_id, "cluster_id": outcome.cluster_id, "agent_endpoint": outcome.agent_endpoint}
    write_private(directory / MANIFEST_FILE, json.dumps(manifest).encode("utf-8"))
    return outcome


def _parse_pin(pin: str) -> bytes:
    """
    Decode a ``sha256:<hex>`` pin.

    :param pin: the pin text.
    :raises EnrollmentFailedError: if it is not a SHA-256 fingerprint.
    """
    digest = pin.removeprefix(PIN_PREFIX)
    try:
        decoded = bytes.fromhex(digest)
    except ValueError as error:
        raise EnrollmentFailedError("the pin must be sha256:<64 hex digits>") from error
    if not pin.startswith(PIN_PREFIX) or len(decoded) != hashlib.sha256().digest_size:
        raise EnrollmentFailedError("the pin must be sha256:<64 hex digits>")
    return decoded
