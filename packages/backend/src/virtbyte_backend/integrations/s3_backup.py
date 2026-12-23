"""
Offsite S3-compatible backup envelope encryption (AES-256-GCM) and AWS Signature v4 client.
"""

import base64
import hashlib
import hmac
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import quote, urlparse

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from virtbyte_contracts import VirtbyteError

__all__ = [
    "BackupEncryption",
    "S3BackupError",
    "S3Bucket",
    "S3Object",
    "S3SigningRequest",
    "S3UploadResult",
    "decrypt_backup_payload",
    "encrypt_backup_payload",
    "sign_s3_headers",
    "upload_backup_object",
]


class S3BackupError(VirtbyteError):
    """
    S3-compatible backup replication or envelope decryption failed.
    """


@dataclass(frozen=True, slots=True)
class S3UploadResult:
    """
    Outcome of uploading an encrypted or plaintext backup manifest bundle to S3.
    """

    object_key: str
    etag: str | None
    bytes_uploaded: int
    encrypted: bool
    sha256: str


@dataclass(frozen=True, slots=True)
class S3Bucket:
    """
    S3-compatible endpoint, bucket and signing credentials.
    """

    endpoint_url: str
    bucket: str
    region: str
    access_key: str = field(repr=False)
    secret_key: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class S3Object:
    """
    Object key within a configured S3 bucket.
    """

    bucket: S3Bucket
    key: str


@dataclass(frozen=True, slots=True)
class S3SigningRequest:
    """
    HTTP method, body digest and optional signing timestamp.
    """

    method: str
    payload_sha256: str
    timestamp: datetime | None = None


@dataclass(frozen=True, slots=True)
class BackupEncryption:
    """
    Envelope encryption selection and optional explicit encryption secret.
    """

    enabled: bool
    secret: str | None = field(default=None, repr=False)


def encrypt_backup_payload(plaintext: bytes, secret: str) -> tuple[bytes, str]:
    """
    Encrypt backup bytes with AES-256-GCM using a fresh 16-byte salt and 12-byte nonce.

    Output format: ``salt (16B) || nonce (12B) || ciphertext_with_tag``.

    :param plaintext: raw JSON/tar backup payload.
    :param secret: encryption secret or bucket credential.
    """
    salt = os.urandom(16)
    nonce = os.urandom(12)
    key = _derive_aes_key(secret, salt)

    ciphertext = AESGCM(key).encrypt(nonce, plaintext, None)
    blob = salt + nonce + ciphertext
    return blob, base64.b64encode(nonce).decode("ascii")


def decrypt_backup_payload(blob: bytes, secret: str) -> bytes:
    """
    Decrypt an AES-256-GCM backup bundle created by ``encrypt_backup_payload``.

    :param blob: salted nonce-prefixed ciphertext.
    :param secret: matching encryption secret.
    :raises S3BackupError: if the blob is malformed or authentication fails.
    """
    if len(blob) < 28:
        raise S3BackupError("encrypted backup payload is too short")

    salt = blob[:16]
    nonce = blob[16:28]
    ciphertext = blob[28:]

    key = _derive_aes_key(secret, salt)
    try:
        return AESGCM(key).decrypt(nonce, ciphertext, None)
    except Exception as error:
        raise S3BackupError(f"failed to decrypt backup payload: {error}") from error


def sign_s3_headers(target: S3Object, request: S3SigningRequest) -> dict[str, str]:
    """
    Compute AWS Signature v4 HTTP headers for an S3 path-style object request.

    :param target: S3 object location and bucket signing credentials.
    :param request: HTTP method, payload SHA-256 and optional signing timestamp.
    :return: AWS Signature v4 HTTP headers for an S3 path-style object request.
    """
    now = (request.timestamp or datetime.now(UTC)).astimezone(UTC)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")

    parsed = urlparse(target.bucket.endpoint_url)
    host = parsed.netloc
    base_path = parsed.path.rstrip("/")

    canonical_uri = f"{base_path}/{quote(target.bucket.bucket, safe='')}/{quote(target.key.lstrip('/'), safe='/')}"
    canonical_headers = f"host:{host}\nx-amz-content-sha256:{request.payload_sha256}\nx-amz-date:{amz_date}\n"
    signed_headers = "host;x-amz-content-sha256;x-amz-date"

    canonical_request = "\n".join(
        [request.method.upper(), canonical_uri, "", canonical_headers, signed_headers, request.payload_sha256]
    )
    scope = f"{date_stamp}/{target.bucket.region}/s3/aws4_request"
    string_to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()]
    )

    k_date = _hmac_sha256(("AWS4" + target.bucket.secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, target.bucket.region)
    k_service = _hmac_sha256(k_region, "s3")
    k_signing = _hmac_sha256(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    return {
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={target.bucket.access_key}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
        "x-amz-date": amz_date,
        "x-amz-content-sha256": request.payload_sha256,
    }


async def upload_backup_object(
    target: S3Object,
    payload: bytes,
    encryption: BackupEncryption,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> S3UploadResult:
    """
    Optionally encrypt the backup payload and upload it using SigV4 PUT.

    :param target: S3 object and configured bucket credentials.
    :param payload: plaintext backup manifest and metadata bytes.
    :param encryption: envelope encryption selection and optional passphrase.
    :param transport: optional HTTPX transport.
    :raises S3BackupError: if the S3 upload fails or returns non-2xx.
    """
    body = payload
    if encryption.enabled:
        body, _ = encrypt_backup_payload(payload, encryption.secret or target.bucket.secret_key)

    payload_sha256 = hashlib.sha256(body).hexdigest()
    headers = sign_s3_headers(target, S3SigningRequest("PUT", payload_sha256))
    headers["content-type"] = "application/octet-stream"
    url = f"{target.bucket.endpoint_url.rstrip('/')}/{target.bucket.bucket}/{target.key.lstrip('/')}"

    try:
        async with httpx.AsyncClient(transport=transport, timeout=30.0) as client:
            response = await client.put(url, content=body, headers=headers)
            response.raise_for_status()
    except httpx.HTTPError as error:
        raise S3BackupError(f"S3 upload failed: {error}") from error

    return S3UploadResult(
        object_key=target.key,
        etag=response.headers.get("etag"),
        bytes_uploaded=len(body),
        encrypted=encryption.enabled,
        sha256=payload_sha256,
    )


def _hmac_sha256(key: bytes, message: str) -> bytes:
    """
    Compute HMAC-SHA256 digest over UTF-8 text.

    :param key: raw HMAC key bytes.
    :param message: string message.
    :return: HMAC-SHA256 digest over UTF-8 text.
    """
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _derive_aes_key(secret: str, salt: bytes) -> bytes:
    """
    Derive a 256-bit AES key from a secret passphrase or key using SHA-256 HMAC.

    :param secret: key material or storage secret.
    :param salt: 16-byte random salt.
    """
    return hmac.new(secret.encode("utf-8"), b"virtbyte-s3-aes256gcm|" + salt, hashlib.sha256).digest()
