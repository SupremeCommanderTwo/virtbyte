"""
The life of an image version.
"""

from enum import StrEnum

__all__ = ["ImageState"]


class ImageState(StrEnum):
    """
    Where an image version is in its life.
    """

    UPLOADING = "UPLOADING"
    PENDING = "PENDING"
    VALIDATING = "VALIDATING"
    READY = "READY"
    FAILED = "FAILED"
