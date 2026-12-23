"""
Common typed accessors for qemu-img JSON metadata.
"""

from typing import Final

__all__ = ["ACCEPTED_FORMATS", "MAX_FILE_BYTES", "MAX_VIRTUAL_BYTES", "format_data"]

MAX_FILE_BYTES: Final[int] = 2 << 30
MAX_VIRTUAL_BYTES: Final[int] = 128 << 30
ACCEPTED_FORMATS: Final[tuple[str, ...]] = ("raw", "qcow2")


def format_data(report: dict[str, object]) -> dict[str, object]:
    """
    Read format-specific metadata, treating absent or null sections as empty.

    :param report: A decoded qemu-img JSON object.
    :raises ValueError: If a nonempty metadata section is not an object.
    :return: Format-specific data.
    """
    section = report.get("format-specific") or {}
    if not isinstance(section, dict):
        raise ValueError("invalid format-specific image metadata")

    data = section.get("data") or {}
    if not isinstance(data, dict):
        raise ValueError("invalid format-specific image data")

    return data
