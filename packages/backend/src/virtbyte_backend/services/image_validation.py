"""
Decide whether an uploaded file is a safe image, and normalize it.
"""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from virtbyte_backend.domain.rules import Refusal, first_refusal
from virtbyte_backend.errors import ImageRejectedError
from virtbyte_backend.integrations.image_store import sync_file
from virtbyte_backend.integrations.image_tool import ImageTool, ToolError, ToolFailedError, ToolTimeoutError
from virtbyte_contracts.file_digest import sha256_file
from virtbyte_contracts.image_report import ACCEPTED_FORMATS, MAX_FILE_BYTES, MAX_VIRTUAL_BYTES, format_data

__all__ = ["Normalized", "normalize"]

SOURCE_NAME: Final[str] = "source"
TARGET_NAME: Final[str] = "image.qcow2"

type Report = dict[str, object]

# Why an image is not self-contained and unencrypted, as the reason code, in the order they are checked.
NOT_PLAIN = (
    Refusal[Report](lambda d: d.get("format") not in ACCEPTED_FORMATS, "unsupported_format"),
    Refusal[Report](lambda d: d.get("backing-filename") or d.get("full-backing-filename"), "backing_file"),
    Refusal[Report](lambda d: d.get("encrypted"), "encrypted"),
    Refusal[Report](lambda d: d.get("snapshots"), "internal_snapshots"),
    Refusal[Report](lambda d: _format_data(d).get("encrypt") or _format_data(d).get("encrypt-format"), "encrypted"),
    Refusal[Report](
        lambda d: _format_data(d).get("data-file") or _format_data(d).get("data-file-raw"), "external_data_file"
    ),
    Refusal[Report](lambda d: _format_data(d).get("corrupt") or d.get("dirty-flag"), "dirty"),
)


@dataclass(frozen=True, slots=True)
class Normalized:
    """
    The descriptor of a normalized artifact.
    """

    path: Path
    sha256: str
    file_bytes: int
    virtual_bytes: int
    source_format: str


async def normalize(tool: ImageTool, workspace: Path) -> Normalized:
    """
    Inspect ``workspace/source``, convert it to a clean qcow2 and verify that.

    The source is never repaired or trusted: a backing file, encryption, an external
    data file, internal snapshots, a dirty or corrupt image, or any format but raw and
    qcow2 is refused. The converted artifact is inspected and checked again.

    :param tool: the sandboxed qemu-img.
    :param workspace: a private directory holding the upload as ``source``.
    :raises ImageRejectedError: with a reason code if the image is not acceptable.
    """
    try:
        return await _normalize(tool, workspace)
    except ToolTimeoutError as error:
        raise ImageRejectedError("tool_timeout") from error
    except ToolFailedError as error:
        raise ImageRejectedError("corrupt") from error
    except ToolError as error:
        raise ImageRejectedError("tool_failed") from error


async def _normalize(tool: ImageTool, workspace: Path) -> Normalized:
    """
    Do the work; the caller turns tool errors into reason codes.

    :param tool: the sandboxed qemu-img.
    :param workspace: the directory holding ``source``.
    """
    described = await tool.info(workspace, SOURCE_NAME)
    source_format = _require_plain(described)
    virtual = _virtual_size(described)
    if source_format == "qcow2":
        await tool.check(workspace, SOURCE_NAME, "qcow2")

    await tool.convert(workspace, SOURCE_NAME, source_format, TARGET_NAME)
    produced = await tool.info(workspace, TARGET_NAME)
    if _require_plain(produced) != "qcow2" or _virtual_size(produced) != virtual:
        raise ImageRejectedError("size_mismatch")

    await tool.check(workspace, TARGET_NAME, "qcow2")

    target = workspace / TARGET_NAME
    await asyncio.to_thread(sync_file, target)
    digest, size = await asyncio.to_thread(sha256_file, target)
    if not 0 < size <= MAX_FILE_BYTES:
        raise ImageRejectedError("too_large")

    return Normalized(target, digest, size, virtual, source_format)


def _require_plain(described: Report) -> str:
    """
    Return the format of a self-contained, unencrypted image, or refuse it.

    :param described: the ``qemu-img info`` report.
    :raises ImageRejectedError: if the image is of another kind.
    :return: The format of a self-contained, unencrypted image, or refuse it.
    """
    code = first_refusal(NOT_PLAIN, described)
    if code is not None:
        raise ImageRejectedError(code)

    return str(described["format"])


def _format_data(described: Report) -> Report:
    """
    Return the format-specific part of the report, empty if the tool gave none.

    :param described: the ``qemu-img info`` report.
    :return: The format-specific part of the report, empty if the tool gave none.
    """
    try:
        return format_data(described)
    except ValueError as error:
        raise ImageRejectedError("invalid_metadata") from error


def _virtual_size(described: Report) -> int:
    """
    Return the virtual size, within the allowed bound.

    :param described: the ``qemu-img info`` report.
    :raises ImageRejectedError: if it is missing or too large.
    :return: The virtual size, within the allowed bound.
    """
    size = described.get("virtual-size")
    out_of_bounds = not isinstance(size, int) or size <= 0 or size > MAX_VIRTUAL_BYTES
    if out_of_bounds or not isinstance(size, int):
        raise ImageRejectedError("too_large")

    return size
