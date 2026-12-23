"""
The base of every error that Virtbyte raises on purpose.
"""

__all__ = ["VirtbyteError"]


class VirtbyteError(Exception):
    """
    Base class of the errors callers are expected to handle.
    """
