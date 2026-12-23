"""
Errors about signing in, users and the browser's CSRF proof.
"""

from fastapi import status

from virtbyte_backend.security.csrf import CsrfError
from virtbyte_contracts import VirtbyteError

__all__ = [
    "ERRORS",
    "CsrfError",
    "IdentityError",
    "InvalidCredentialsError",
    "LoginCapacityError",
    "SignInDisabledError",
    "SignInFailedError",
    "SignInUnavailableError",
    "UserConflictError",
    "UserDisabledError",
    "UserNotFoundError",
]


class IdentityError(VirtbyteError):
    """
    A change to identities was refused.
    """


class LoginCapacityError(IdentityError):
    """
    Too many sign-ins are pending; the caller should retry later.
    """


class UserDisabledError(IdentityError):
    """
    The user exists but has been disabled by an administrator.
    """


class InvalidCredentialsError(IdentityError):
    """
    The supplied username or password did not match an active local account.
    """


class UserNotFoundError(IdentityError):
    """
    The requested user account does not exist.
    """


class UserConflictError(IdentityError):
    """
    The username or email conflicts with an existing user account.
    """


class SignInDisabledError(VirtbyteError):
    """
    Sign-in through a provider is off: the backend runs in local mode.
    """


class SignInUnavailableError(VirtbyteError):
    """
    A sign-in cannot start now: the provider is unusable or too many are pending.
    """


class SignInFailedError(VirtbyteError):
    """
    A sign-in could not be completed; callers learn nothing more.
    """


# The HTTP answer of each error here: its status and message. A message of None shows the error's own text,
# which only errors written for callers may do; "{error}" in a message is replaced by that text.
ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    SignInDisabledError: (status.HTTP_404_NOT_FOUND, "OIDC is disabled"),
    SignInUnavailableError: (status.HTTP_503_SERVICE_UNAVAILABLE, "Authentication could not be completed."),
    SignInFailedError: (status.HTTP_400_BAD_REQUEST, "Authentication could not be completed."),
    InvalidCredentialsError: (status.HTTP_401_UNAUTHORIZED, "Invalid username or password."),
    UserDisabledError: (status.HTTP_403_FORBIDDEN, "User account is disabled."),
    UserNotFoundError: (status.HTTP_404_NOT_FOUND, "User not found."),
    UserConflictError: (status.HTTP_409_CONFLICT, "{error}"),
    CsrfError: (status.HTTP_403_FORBIDDEN, "CSRF check failed"),
}
