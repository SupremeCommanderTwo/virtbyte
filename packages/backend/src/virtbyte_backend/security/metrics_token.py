"""
The bearer token that guards ``GET /metrics``: read once from a private file.
"""

import hmac
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from virtbyte_backend.settings import BackendSettings, ConfigurationError

__all__ = ["MetricsAccess", "MetricsToken", "load_token"]

TOKEN_PATTERN = re.compile(r"^[0-9a-f]{64}$")


MAX_TOKEN_FILE_BYTES: Final[int] = 128


class MetricsToken:
    """
    The scrape credential, compared in constant time and never logged.
    """

    def __init__(self, token: str) -> None:
        """
        Hold a validated token.

        :param token: 64 lowercase hexadecimal characters.
        """
        self._token = token.encode()

    def matches(self, presented: str | None) -> bool:
        """
        Compare an ``Authorization`` header to the token.

        :param presented: the header value, if any.
        """
        expected = b"Bearer " + self._token
        return hmac.compare_digest((presented or "").encode(), expected)


@dataclass(frozen=True, slots=True)
class MetricsAccess:
    """
    Startup-validated scrape credential and permitted HTTP hostnames.
    """

    token: MetricsToken = field(repr=False)
    allowed_hosts: frozenset[str]

    @classmethod
    def from_settings(cls, settings: BackendSettings) -> MetricsAccess | None:
        """
        Load the optional exporter credential and normalize its host allowlist once.

        :param settings: validated backend settings.
        :return: The optional exporter credential and normalize its host allowlist once.
        """
        if settings.metrics_token_file is None:
            return None

        token = load_token(settings.metrics_token_file, mounted=settings.metrics_token_mounted)
        hosts = frozenset(host.strip().lower() for host in settings.metrics_allowed_hosts.split(",") if host.strip())
        return cls(token, hosts)


def load_token(path: Path, *, mounted: bool = False) -> MetricsToken:
    """
    Read the token from a private file, refusing anything looser.

    :param path: the token file.
    :param mounted: whether an orchestrator mounted it read-only.
    :raises ConfigurationError: if it is a symlink, not ours, readable by others,
        oversized or not a 64-character hexadecimal token.
    :return: The token from a private file, refusing anything looser.
    """
    try:
        status_info = path.lstat()
        if stat.S_ISLNK(status_info.st_mode) or not stat.S_ISREG(status_info.st_mode):
            raise ConfigurationError("the metrics token must be a regular file")

        _require_private(status_info, mounted=mounted)
        if status_info.st_size > MAX_TOKEN_FILE_BYTES:
            raise ConfigurationError("the metrics token file is too large")

        content = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigurationError(f"the metrics token is unreadable: {error}") from error

    if not TOKEN_PATTERN.fullmatch(content):
        raise ConfigurationError("the metrics token must be 64 hexadecimal characters")

    return MetricsToken(content)


def _require_private(status_info: os.stat_result, *, mounted: bool) -> None:
    """
    Require a file that only a trusted owner can write.

    A file we own must not be readable by anyone else. A mounted secret may be owned
    by anyone and world-readable (the orchestrator decided that), but never writable
    by group or others.

    :param status_info: the file's ``lstat`` result.
    :param mounted: whether an orchestrator mounted the file read-only.
    :raises ConfigurationError: if it is too open or foreign.
    """
    owner, mode = status_info.st_uid, status_info.st_mode
    if owner == os.getuid() and not mode & 0o077:
        return

    if mounted and not mode & 0o022:
        return

    raise ConfigurationError(
        "the metrics token must be owned by this user with mode 0600 (or mounted read-only with metrics_token_mounted)"
    )
