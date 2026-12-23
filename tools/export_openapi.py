"""
Write the backend's OpenAPI schema; the frontend generates its client from it.
"""

import json
import sys
from pathlib import Path

from virtbyte_backend.main import create_app
from virtbyte_backend.settings import BackendSettings

__all__ = ["export"]


def export(destination: Path) -> None:
    """
    Write the OpenAPI schema of the control plane as JSON.

    :param destination: the file to write.
    """
    schema = create_app(BackendSettings()).openapi()
    destination.write_text(json.dumps(schema, indent=2), encoding="utf-8")


if __name__ == "__main__":
    export(Path(sys.argv[1]))
