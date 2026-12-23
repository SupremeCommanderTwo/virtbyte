"""
Errors about invitations and admitting agents.
"""

from fastapi import status

from virtbyte_backend.security.issuer import InvalidAgentUrlError
from virtbyte_contracts import VirtbyteError

__all__ = [
    "ERRORS",
    "AdmissionError",
    "EnrollmentDisabledError",
    "EnrollmentError",
    "EnrollmentNotFoundError",
    "InvalidAgentUrlError",
    "InvitationQuotaError",
]


class EnrollmentError(VirtbyteError):
    """
    An invitation request was refused.
    """


class EnrollmentDisabledError(VirtbyteError):
    """
    Guided enrollment is not configured on this backend.
    """


class EnrollmentNotFoundError(EnrollmentError):
    """
    No such invitation in this cluster.
    """


class InvitationQuotaError(EnrollmentError):
    """
    The cluster already has the maximum number of unused invitations.
    """


class AdmissionError(EnrollmentError):
    """
    An agent's enrollment was refused; the reason is never shown to the agent.
    """


# The HTTP answer of each error here: its status and message. A message of None shows the error's own text,
# which only errors written for callers may do; "{error}" in a message is replaced by that text.
ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    EnrollmentError: (status.HTTP_409_CONFLICT, None),
    EnrollmentDisabledError: (status.HTTP_503_SERVICE_UNAVAILABLE, "enrollment is disabled"),
    EnrollmentNotFoundError: (status.HTTP_404_NOT_FOUND, "invitation not found"),
    InvitationQuotaError: (status.HTTP_409_CONFLICT, "too many unused invitations"),
    AdmissionError: (status.HTTP_403_FORBIDDEN, "enrollment refused"),
    InvalidAgentUrlError: (status.HTTP_422_UNPROCESSABLE_CONTENT, None),
}
