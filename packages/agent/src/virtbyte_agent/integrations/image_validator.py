"""
Bounded agent-host disk image inspection, safety verification, and normalization via ``qemu-img``.
"""

import asyncio
import json
import os
import shutil
import tempfile
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from fastapi import HTTPException, status

from virtbyte_contracts.file_digest import StreamSizeError, copy_hashed_stream, sha256_file
from virtbyte_contracts.image_report import ACCEPTED_FORMATS, MAX_FILE_BYTES, MAX_VIRTUAL_BYTES, format_data

__all__ = ["ValidatedDiskImage", "validate_and_normalize_image", "validate_local_image"]

TOOL_TIMEOUT_SECONDS: Final[float] = 300.0
CPU_SECONDS: Final[int] = 60


@dataclass(frozen=True, slots=True)
class ValidatedDiskImage:
    """
    Normalized, self-contained qcow2 image artifact verified on the hypervisor agent host.
    """

    path: Path
    sha256: str
    file_bytes: int
    virtual_bytes: int
    source_format: str


async def validate_and_normalize_image(
    chunks: AsyncIterator[bytes],
    declared_length: int,
    *,
    expected_sha256: str | None = None,
    work_root: Path | None = None,
) -> tuple[ValidatedDiskImage, Path]:
    """
    Stream uploaded image bytes into a temporary workspace, verify safety rules, and convert to qcow2.

    The caller is responsible for removing the returned temporary workspace directory when done.

    :param chunks: incoming raw/qcow2 byte stream.
    :param declared_length: exact declared payload length in bytes.
    :param expected_sha256: optional declared lowercase hex SHA-256 of the source upload.
    :param work_root: optional writable directory on the agent host for temporary scratch files.
    :raises HTTPException: 422 on invalid/unsafe images or 503 if ``qemu-img`` is unavailable.
    """
    qemu_img = shutil.which("qemu-img")
    if qemu_img is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "qemu-img is required on the agent host to validate boot disk images",
        )

    if work_root is not None:
        await asyncio.to_thread(work_root.mkdir, mode=0o700, parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix="virtbyte-img-", dir=str(work_root) if work_root else None))
    os.chmod(workspace, 0o700)

    source_path = workspace / "source"
    try:
        actual_sha, actual_size = await _write_stream(source_path, chunks, declared_length)
        if actual_size != declared_length:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "image upload size does not match Content-Length"
            )

        if expected_sha256 is not None and actual_sha != expected_sha256:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "uploaded image SHA-256 does not match declaration"
            )

        return await validate_local_image(source_path, workspace), workspace
    except BaseException:
        await asyncio.to_thread(shutil.rmtree, workspace, True)
        raise


async def validate_local_image(
    source_path: Path,
    workspace: Path,
    *,
    accepted_formats: tuple[str, ...] = ACCEPTED_FORMATS,
) -> ValidatedDiskImage:
    """
    Validate an existing local disk file inside ``workspace`` and normalize it to standalone qcow2.

    :param source_path: local file inside ``workspace``.
    :param workspace: isolated scratch directory where ``image.qcow2`` is produced.
    :param accepted_formats: allowed source ``qemu-img`` format names.
    :raises HTTPException: 422 on unsafe/invalid images or 503 if ``qemu-img`` is missing.
    """
    qemu_img = shutil.which("qemu-img")
    if qemu_img is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "qemu-img is required on the agent host to validate boot disk images",
        )

    source_name = source_path.name
    described = await _run_qemu_json(qemu_img, workspace, "info", "--output=json", source_name)
    source_format = _require_plain_format(described, accepted_formats=accepted_formats)
    virtual_bytes = _require_virtual_size(described)
    if source_format == "qcow2":
        await _run_qemu_json(qemu_img, workspace, "check", "-f", "qcow2", "--output=json", source_name)

    target_name = "image.qcow2"
    await _run_qemu(qemu_img, workspace, "convert", "-f", source_format, "-O", "qcow2", source_name, target_name)
    await asyncio.to_thread(source_path.unlink, missing_ok=True)

    produced = await _run_qemu_json(qemu_img, workspace, "info", "--output=json", target_name)
    if _require_plain_format(produced) != "qcow2" or _require_virtual_size(produced) != virtual_bytes:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "normalized qcow2 image failed geometry check")

    await _run_qemu_json(qemu_img, workspace, "check", "-f", "qcow2", "--output=json", target_name)
    target_path = workspace / target_name
    digest, size = await asyncio.to_thread(sha256_file, target_path)
    if not 0 < size <= MAX_FILE_BYTES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "normalized qcow2 image exceeds size limit")

    return ValidatedDiskImage(target_path, digest, size, virtual_bytes, source_format)


async def _write_stream(target: Path, chunks: AsyncIterator[bytes], limit: int) -> tuple[str, int]:
    """
    Write stream chunks to ``target`` up to ``limit`` bytes and return ``(sha256, bytes_written)``.

    :param target: file path inside private temporary workspace.
    :param chunks: incoming async byte iterator.
    :param limit: maximum allowed bytes.
    """
    fd = os.open(target, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        try:
            digest, written = await copy_hashed_stream(chunks, handle, limit)
        except StreamSizeError as error:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "image payload exceeded declared size"
            ) from error

        handle.flush()
    return digest, written


async def _run_qemu_json(qemu_img: str, workspace: Path, *args: str) -> dict[str, object]:
    """
    Execute bounded ``qemu-img`` and parse JSON stdout.

    :param qemu_img: resolved ``qemu-img`` binary path.
    :param workspace: working directory containing source/target files.
    :param args: fixed ``qemu-img`` subcommand arguments.
    """
    stdout = await _run_qemu(qemu_img, workspace, *args)
    try:
        parsed = json.loads(stdout)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid qemu-img JSON report") from exc

    if not isinstance(parsed, dict):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "unexpected qemu-img output structure")
    return parsed


async def _run_qemu(qemu_img: str, workspace: Path, *args: str) -> str:
    """
    Run ``qemu-img`` inside ``workspace`` with CPU/descriptor limits via ``prlimit`` when installed.

    :param qemu_img: resolved ``qemu-img`` binary path.
    :param workspace: isolated directory.
    :param args: subcommand arguments.
    """
    prlimit = shutil.which("prlimit")
    cmd = (
        [prlimit, f"--cpu={CPU_SECONDS}", "--nofile=64", qemu_img, *args] if prlimit is not None else [qemu_img, *args]
    )
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(workspace),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={"PATH": "/usr/bin:/bin"},
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=TOOL_TIMEOUT_SECONDS)
    except (TimeoutError, asyncio.CancelledError) as error:
        await _stop_process(proc)
        if isinstance(error, asyncio.CancelledError):
            raise

        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "image validation timed out") from error

    if proc.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace").strip() or "qemu-img rejected image"
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail[:240])
    return stdout.decode("utf-8", errors="replace")


async def _stop_process(process: asyncio.subprocess.Process) -> None:
    """
    Kill and reap a subprocess even if it exits concurrently.

    :param process: Owned qemu-img process.
    :return: None after the child has been reaped.
    """
    try:
        process.kill()
    except ProcessLookupError:
        return

    await process.communicate()


def _require_plain_format(described: dict[str, object], accepted_formats: tuple[str, ...] = ACCEPTED_FORMATS) -> str:
    """
    Ensure an inspected disk image is a plain, unencrypted raw/qcow2 disk without backing files.

    :param described: parsed ``qemu-img info --output=json`` object.
    :param accepted_formats: permitted source disk formats.
    """
    fmt = described.get("format")
    if fmt not in accepted_formats:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"unsupported image format: {fmt}")

    try:
        fmt_data = format_data(described)
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    checks = (
        (described.get("backing-filename") or described.get("full-backing-filename"), "backing_file"),
        (described.get("encrypted") or fmt_data.get("encrypt") or fmt_data.get("encrypt-format"), "encrypted"),
        (described.get("snapshots"), "internal_snapshots"),
        (fmt_data.get("data-file") or fmt_data.get("data-file-raw"), "external_data_file"),
        (fmt_data.get("corrupt") or described.get("dirty-flag"), "dirty"),
    )
    for failed, code in checks:
        if failed:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"rejected image ({code})")
    return str(fmt)


def _require_virtual_size(described: dict[str, object]) -> int:
    """
    Validate virtual image size within bounded limits.

    :param described: parsed ``qemu-img info --output=json`` object.
    """
    size = described.get("virtual-size")
    if not isinstance(size, int) or size <= 0 or size > MAX_VIRTUAL_BYTES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "image virtual size out of allowed range")
    return size
