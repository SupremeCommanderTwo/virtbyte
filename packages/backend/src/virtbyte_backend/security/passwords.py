"""
Scrypt password hashing and constant-time verification for local user accounts.
"""

import hashlib
import hmac
import secrets
from typing import Final

__all__ = ["hash_password", "verify_password"]

SCRYPT_N: Final[int] = 16384
SCRYPT_R: Final[int] = 8
SCRYPT_P: Final[int] = 1
KEY_BYTES: Final[int] = 32
SALT_BYTES: Final[int] = 16
FORMAT_PREFIX: Final[str] = "scrypt"


def hash_password(password: str) -> str:
    """
    Hash a plaintext password using scrypt and a random 16-byte salt.

    :param password: the raw password to hash.
    :return: encoded ``scrypt$<salt_hex>$<digest_hex>`` string.
    """
    salt = secrets.token_bytes(SALT_BYTES)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=KEY_BYTES)
    return f"{FORMAT_PREFIX}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """
    Verify ``password`` against a stored ``scrypt$<salt>$<digest>`` hash in constant time.

    :param password: candidate plaintext password.
    :param stored_hash: stored encoded hash from the database.
    :return: ``True`` only if the password matches cleanly.
    """
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != FORMAT_PREFIX:
        return False

    try:
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
    except ValueError:
        return False

    if len(salt) != SALT_BYTES or len(expected) != KEY_BYTES:
        return False

    actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=KEY_BYTES)
    return hmac.compare_digest(actual, expected)
