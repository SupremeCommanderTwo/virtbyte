"""
SSRF-guarded, bounded HTTP(S) streaming downloader for agent pool ingestion.
"""

import asyncio
import hashlib
import ipaddress
import os
import shutil
import socket
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from urllib.parse import urljoin, urlparse

import httpx
from fastapi import HTTPException, status

__all__ = ["MAX_URL_PULL_BYTES", "DownloadConstraints", "DownloadedUrlFile", "download_url_to_file"]

MAX_URL_PULL_BYTES: Final[int] = 4 * (1 << 30)
MAX_REDIRECTS: Final[int] = 5
LINKED_CLONE_IGNORE = ()


@dataclass(frozen=True, slots=True)
class DownloadedUrlFile:
    """
    Downloaded remote artifact staged inside a private temporary directory.
    """

    path: Path
    sha256: str
    file_bytes: int


@dataclass(frozen=True, slots=True)
class DownloadConstraints:
    """
    Byte cap and optional exact source length and SHA-256 digest.
    """

    max_bytes: int = MAX_URL_PULL_BYTES
    expected_sha256: str | None = None
    expected_bytes: int | None = None

    @property
    def byte_limit(self) -> int:
        """
        Return the effective download byte cap.

        :return: The effective download byte cap.
        """
        return min(self.max_bytes, self.expected_bytes) if self.expected_bytes is not None else self.max_bytes


async def download_url_to_file(
    source_url: str,
    *,
    work_root: Path | None = None,
    constraints: DownloadConstraints = DownloadConstraints(),
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[DownloadedUrlFile, Path]:
    """
    Stream a remote HTTP(S) image or ISO into a private temporary workspace with SSRF and checksum guards.

    The caller owns cleanup of the returned temporary workspace directory.

    :param source_url: source HTTP or HTTPS URL.
    :param work_root: optional writable directory on the agent host for temporary scratch files.
    :param constraints: maximum and expected size and optional checksum.
    :param transport: optional HTTPX transport override for unit tests.
    :raises HTTPException: on disallowed URL targets, upstream HTTP failure, size cap or hash mismatch.
    """
    byte_limit = constraints.byte_limit
    if byte_limit <= 0 or byte_limit > constraints.max_bytes:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "requested pull size exceeds agent limit")

    if work_root is not None:
        await asyncio.to_thread(work_root.mkdir, mode=0o700, parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix="virtbyte-pull-", dir=str(work_root) if work_root else None))
    os.chmod(workspace, 0o700)
    target = workspace / "downloaded"

    try:
        actual_sha, written = await _fetch_with_redirects(source_url, target, constraints, transport=transport)
        if written <= 0:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "remote URL returned empty payload")

        if constraints.expected_bytes is not None and written != constraints.expected_bytes:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "remote URL byte length mismatch")

        if constraints.expected_sha256 is not None and actual_sha != constraints.expected_sha256:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "remote URL SHA-256 mismatch")

        return DownloadedUrlFile(path=target, sha256=actual_sha, file_bytes=written), workspace
    except BaseException:
        await asyncio.to_thread(shutil.rmtree, workspace, True)
        raise


async def _fetch_with_redirects(
    source_url: str, target: Path, constraints: DownloadConstraints, *, transport: httpx.AsyncBaseTransport | None
) -> tuple[str, int]:
    """
    Validate the URL and manually follow a bounded number of safe redirects.

    :param source_url: initial HTTP or HTTPS URL.
    :param target: local destination file.
    :param constraints: byte cap and expected length of the source.
    :param transport: optional test transport.
    """
    current = source_url
    timeout = httpx.Timeout(connect=15.0, read=60.0, write=30.0, pool=15.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, transport=transport) as client:
        for _ in range(MAX_REDIRECTS + 1):
            await _assert_safe_url(current, resolve_dns=transport is None)
            async with client.stream("GET", current) as response:
                redirect = _redirect_location(response, current)
                if redirect is not None:
                    current = redirect
                    continue

                _check_declared_length(
                    response.headers.get("content-length"), constraints.byte_limit, constraints.expected_bytes
                )
                return await _write_response_chunks(response, target, constraints.byte_limit)

    raise HTTPException(status.HTTP_502_BAD_GATEWAY, "too many redirects while downloading source URL")


def _redirect_location(response: httpx.Response, current: str) -> str | None:
    """
    Resolve a redirect or raise on an unsuccessful HTTP response.

    :param response: current upstream response.
    :param current: URL that produced the response.
    :return: A redirect or raise on an unsuccessful HTTP response.
    """
    if response.status_code in {301, 302, 303, 307, 308}:
        location: str | None = response.headers.get("location")
        if not location:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "redirect response missing Location header")

        return urljoin(current, location)

    if response.status_code >= 400:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"remote URL returned HTTP {response.status_code}")

    return None


def _check_declared_length(header: str | None, byte_limit: int, expected_bytes: int | None) -> None:
    """
    Reject oversized or mismatched Content-Length headers before streaming begins.

    :param header: raw Content-Length response header.
    :param byte_limit: hard transfer byte limit.
    :param expected_bytes: optional exact declared size.
    """
    if header is None or not header.strip().isdigit():
        return

    declared = int(header.strip())
    if declared <= 0 or declared > byte_limit:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "remote Content-Length exceeds allowed limit")

    if expected_bytes is not None and declared != expected_bytes:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "remote Content-Length does not match expected_bytes"
        )


async def _write_response_chunks(response: httpx.Response, target: Path, byte_limit: int) -> tuple[str, int]:
    """
    Stream HTTP response chunks into ``target`` while hashing and enforcing ``byte_limit``.

    :param response: open HTTPX streaming response.
    :param target: local destination file.
    :param byte_limit: maximum allowed payload bytes.
    """
    digest = hashlib.sha256()
    written = 0
    fd = os.open(target, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        async for chunk in response.aiter_bytes(chunk_size=1 << 20):
            written += len(chunk)
            if written > byte_limit:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "remote download exceeded byte limit")

            digest.update(chunk)
            handle.write(chunk)
        handle.flush()

    return digest.hexdigest(), written


async def _assert_safe_url(raw_url: str, *, resolve_dns: bool) -> None:
    """
    Reject non-HTTP(S) schemes, localhost names, and loopback/link-local/metadata IP addresses.

    :param raw_url: candidate URL string.
    :param resolve_dns: whether to resolve hostnames via system DNS.
    """
    parsed = urlparse(raw_url)
    host = (parsed.hostname or "").strip().lower()
    if parsed.scheme not in {"http", "https"} or not host:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "source_url must be http:// or https://")

    if host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "localhost source URLs are forbidden")

    try:
        _check_ip(ipaddress.ip_address(host))
        return
    except ValueError:
        pass

    if not resolve_dns:
        return

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"cannot resolve source URL host: {exc}") from exc

    for _, _, _, _, sockaddr in infos:
        addr_raw = str(sockaddr[0]).split("%", 1)[0]
        _check_ip(ipaddress.ip_address(addr_raw))


def _check_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    """
    Forbid loopback, link-local (cloud metadata), unspecified, and multicast targets.

    :param addr: parsed IP address.
    """
    if addr.is_loopback or addr.is_link_local or addr.is_unspecified or addr.is_multicast:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"forbidden target IP range: {addr}")
