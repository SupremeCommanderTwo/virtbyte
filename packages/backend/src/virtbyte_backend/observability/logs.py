"""
Process logging: plain text for people, JSON lines for log pipelines.
"""

import json
import logging
import sys
from datetime import UTC, datetime

__all__ = ["configure_logging"]


class _JsonFormatter(logging.Formatter):
    """
    One JSON object per line, with the exception text when there is one.
    """

    def format(self, record: logging.LogRecord) -> str:
        """
        Render a record.

        :param record: the log record.
        """
        document = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            document["exception"] = self.formatException(record.exc_info)

        return json.dumps(document)


def configure_logging(level: str, log_format: str) -> None:
    """
    Send every log record to standard error in the chosen format.

    Secrets never reach a log call in this code base; this only chooses the shape.

    :param level: ``DEBUG``, ``INFO``, ``WARNING`` or ``ERROR``.
    :param log_format: ``text`` or ``json``.
    """
    handler = logging.StreamHandler(sys.stderr)
    if log_format == "json":
        handler.setFormatter(_JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))

    logging.basicConfig(level=level, handlers=[handler], force=True)
