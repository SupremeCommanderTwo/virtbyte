"""
Random tokens, and the hashes the database stores in their place.
"""

import hashlib
import secrets
from typing import Final

__all__ = ["hash_token", "new_token"]

TOKEN_BYTES: Final[int] = 32


def new_token() -> str:
    """
    Return a new URL-safe random token of 256 bits.

    :return: A new URL-safe random token of 256 bits.
    """
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> bytes:
    """
    Return the SHA-256 of ``token``; the database never stores the token itself.

    :param token: a token from :func:`new_token`, or whatever a client presented.
    :return: The SHA-256 of ``token``; the database never stores the token itself.
    """
    return hashlib.sha256(token.encode("utf-8")).digest()
