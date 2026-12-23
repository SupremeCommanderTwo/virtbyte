"""
CSRF proofs for browser mutations: an origin check plus a signed double submit.
"""

import hashlib
import hmac
import secrets
import time
from collections.abc import Callable
from typing import Final
from urllib.parse import urlsplit

from virtbyte_contracts import VirtbyteError

__all__ = ["CsrfError", "CsrfGuard"]

PROOF_LIFETIME_SECONDS: Final[int] = 1800
_LOOPBACK_HOSTS: Final[frozenset[str]] = frozenset({"localhost", "127.0.0.1", "::1"})


class CsrfError(VirtbyteError):
    """
    A mutation lacked a valid CSRF proof.
    """


class CsrfGuard:
    """
    Issues and checks proofs bound to the browser's session or operator cookie.
    """

    def __init__(
        self, *, public_origin: str, secret: str | None = None, clock: Callable[[], float] = time.time
    ) -> None:
        """
        Create the guard.

        :param public_origin: the only origin allowed to send mutations.
        :param secret: signing key shared by replicas; random per process if omitted.
        :param clock: the source of seconds since the epoch.
        """
        self._origin = public_origin.rstrip("/")
        self._allowed_origins = _allowed_origins(self._origin)
        self._key = (secret or secrets.token_urlsafe(32)).encode("utf-8")
        self._clock = clock

    def issue(self, binding: str) -> str:
        """
        Create a proof for a browser.

        :param binding: the browser's session or operator cookie value.
        :return: a token the page sends back in ``X-CSRF-Token``.
        """
        expires = int(self._clock()) + PROOF_LIFETIME_SECONDS
        return f"{expires}.{self._sign(binding, expires)}"

    def check_origin(self, origin: str | None) -> None:
        """
        Require the request to come from the allowed origin (or matching loopback alias).

        :param origin: the ``Origin`` header, if any.
        :raises CsrfError: if it is absent or different.
        """
        if origin not in self._allowed_origins:
            raise CsrfError("request origin is not allowed")

    def verify(self, *, binding: str, token: str | None, origin: str | None) -> None:
        """
        Check a mutation's proof.

        :param binding: the browser's session or operator cookie value.
        :param token: the ``X-CSRF-Token`` header, if any.
        :param origin: the ``Origin`` header, if any.
        :raises CsrfError: if the origin is wrong or the token is missing, forged,
            bound to another browser or expired.
        """
        self.check_origin(origin)
        if not token:
            raise CsrfError("CSRF token is missing")

        expires_text, _, signature = token.partition(".")
        if not expires_text.isdigit() or int(expires_text) < self._clock():
            raise CsrfError("CSRF token expired")

        if not hmac.compare_digest(signature, self._sign(binding, int(expires_text))):
            raise CsrfError("CSRF token does not match this browser")

    def _sign(self, binding: str, expires: int) -> str:
        """
        Return the signature of a binding and expiry.

        :param binding: the browser's cookie value.
        :param expires: seconds since the epoch at which the proof ends.
        :return: The signature of a binding and expiry.
        """
        message = f"virtbyte-csrf:{binding}:{expires}".encode()
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()


def _allowed_origins(public_origin: str) -> frozenset[str]:
    """
    Build the set of allowed request origins, accepting loopback host aliases on the same scheme and port.

    :param public_origin: normalized configured public origin without trailing slash.
    :return: The set of allowed request origins, accepting loopback host aliases on the same scheme and port.
    """
    parsed = urlsplit(public_origin)
    if parsed.hostname not in _LOOPBACK_HOSTS or parsed.scheme not in {"http", "https"}:
        return frozenset({public_origin})

    port = f":{parsed.port}" if parsed.port is not None else ""
    return frozenset(f"{parsed.scheme}://{host}{port}" for host in ("localhost", "127.0.0.1", "[::1]"))
