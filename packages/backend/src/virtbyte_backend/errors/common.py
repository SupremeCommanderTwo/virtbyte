"""
Errors about what can go wrong anywhere: bad input, a constraint, the database or metrics being unavailable.
"""

from fastapi import status

from virtbyte_contracts import VirtbyteError

__all__ = [
    "ERRORS",
    "DatabaseUnavailableError",
    "DuplicateError",
    "InvalidRequestError",
    "MetricsBusyError",
    "MetricsUnavailableError",
    "SchemaOutdatedError",
]


class DuplicateError(VirtbyteError):
    """
    A unique constraint rejected a new row.
    """


class InvalidRequestError(VirtbyteError, ValueError):
    """
    A value the caller gave is out of bounds; the message says which and is safe to show.
    """


class MetricsBusyError(VirtbyteError):
    """
    All configured exporter scrape slots are occupied.
    """


class MetricsUnavailableError(VirtbyteError):
    """
    The metrics snapshot failed or ran out of time; nothing partial is served.
    """


class DatabaseUnavailableError(VirtbyteError):
    """
    The database cannot be reached or queried.
    """


class SchemaOutdatedError(VirtbyteError):
    """
    The database schema is not at the revision this code expects.
    """


# The HTTP answer of each error here: its status and message. A message of None shows the error's own text,
# which only errors written for callers may do; "{error}" in a message is replaced by that text.
ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    InvalidRequestError: (status.HTTP_422_UNPROCESSABLE_CONTENT, None),
    MetricsBusyError: (status.HTTP_503_SERVICE_UNAVAILABLE, "too many scrapes"),
    MetricsUnavailableError: (status.HTTP_503_SERVICE_UNAVAILABLE, "metrics unavailable"),
    DatabaseUnavailableError: (status.HTTP_503_SERVICE_UNAVAILABLE, "database unavailable"),
    SchemaOutdatedError: (status.HTTP_503_SERVICE_UNAVAILABLE, "the schema is not at the expected revision"),
}
