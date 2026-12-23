"""
The source of the current time; tests substitute their own.
"""

from collections.abc import Callable
from datetime import UTC, datetime

__all__ = ["Clock", "utc_now"]

type Clock = Callable[[], datetime]


def utc_now() -> datetime:
    """
    Return the current time, timezone-aware, in UTC.

    :return: The current time, timezone-aware, in UTC.
    """
    return datetime.now(UTC)
